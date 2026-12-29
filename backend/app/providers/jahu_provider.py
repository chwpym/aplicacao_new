import httpx
import json
import re
import html as html_lib
import logging
from typing import List, Dict, Any, Optional, Tuple
from urllib.parse import quote_plus
from app.providers.base_provider import BaseProvider
from app.services.normalization_service import normalization_service

logger = logging.getLogger(__name__)


class JahuProvider(BaseProvider):
    """
    Provedor nativo para extração e normalização de dados do novo catálogo da Jahu Borrachas
    (plataforma Zydon em Next.js SSR — https://b2b2.jahu.com.br).

    Fluxo (Discovery-Hydration 100% público, sem necessidade de login/sessão):
    1. Busca o termo em GET https://b2b2.jahu.com.br/busca?q=<termo> e extrai os produtos
       do payload Next.js Flight (self.__next_f.push).
    2. Seleciona o produto com correspondência real (evitando falsos positivos fuzzy)
       em SKU, Cód. Fabricante, Cód. Original ou Conversão.
    3. Hidrata os detalhes completos em GET https://b2b2.jahu.com.br/produto/<sku>,
       resolvendo o chunk RSC específico do produto principal (long_description) sem
       misturar com os chunks de similarProducts.
    4. Extrai galeria de fotos reais (URLs públicas Zydon), ficha técnica (NCM, EAN,
       múltiplo, peso/dimensões), similares nativos e as 3 tabelas HTML padronizadas:
       Aplicações, Número Original e Conversão.
    5. Pré-extrai motorização e normaliza todas as aplicações e referências cruzadas.

    Nota: A versão anterior (WMW b2b.jahu.com.br) foi preservada em
    `jahu_provider_wmw_legacy.py` como cópia de segurança.
    """

    BASE_URL = "https://b2b2.jahu.com.br"

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        }

    # ------------------------------------------------------------------
    # Utilitários de Parse do Next.js Flight (RSC SSR)
    # ------------------------------------------------------------------

    @staticmethod
    def _extrair_flight_payload(page_html: str) -> str:
        """Extrai e concatena todos os chunks de string de self.__next_f.push([1, ...])."""
        chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', page_html, re.S)
        parts: List[str] = []
        for raw in chunks:
            try:
                parts.append(json.loads(f'"{raw}"'))
            except Exception:
                parts.append(raw.replace('\\"', '"').replace('\\\\', '\\'))
        return "".join(parts)

    @staticmethod
    def _parse_rsc_text_chunks(flight_text: str) -> Dict[str, str]:
        """
        Mapeia chunks de texto RSC no formato `<hex_id>:T<hex_byte_len>,<conteudo>`
        para um dicionário `{"$<hex_id>": "<conteudo>"}` usando contagem exata de bytes UTF-8.
        Observação: chunks `T` consecutivos no Next.js Flight não têm `\\n` entre si;
        o próximo chunk inicia exatamente no byte `content_end` do anterior.
        """
        text_map: Dict[str, str] = {}
        raw_bytes = flight_text.encode("utf-8", errors="ignore")
        pattern = re.compile(rb'([0-9a-fA-F]+):T([0-9a-fA-F]+),')

        pos = 0
        total = len(raw_bytes)
        while pos < total:
            m = pattern.search(raw_bytes, pos)
            if not m:
                break
            start = m.start()
            # Aceita apenas início de linha (\n), início do buffer (0) ou colado ao fim do chunk anterior (pos)
            if start > 0 and start != pos and raw_bytes[start - 1 : start] != b"\n":
                pos = m.end()
                continue
            chunk_id = m.group(1).decode("ascii")
            byte_len = int(m.group(2).decode("ascii"), 16)
            content_start = m.end()
            content_end = min(total, content_start + byte_len)
            content = raw_bytes[content_start:content_end].decode("utf-8", errors="replace")
            text_map[f"${chunk_id}"] = content
            pos = content_end

        return text_map

    @staticmethod
    def _extract_json_after_marker(text: str, marker: str) -> Optional[Any]:
        """Localiza `marker` no texto e decodifica o primeiro objeto/array JSON válido a partir dele."""
        idx = text.find(marker)
        if idx == -1:
            return None
        start = text.find("{", idx)
        if start == -1:
            return None
        decoder = json.JSONDecoder()
        try:
            obj, _ = decoder.raw_decode(text, start)
            return obj
        except Exception:
            return None

    @staticmethod
    def _clean_cell(value: str) -> str:
        """Remove tags HTML, decodifica entidades e normaliza placeholders vazios ('-')."""
        cleaned = html_lib.unescape(re.sub(r"<[^>]+>", "", value or "")).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if cleaned in {"-", "--", "N/A"}:
            return ""
        return cleaned

    @classmethod
    def _parse_html_sections(cls, long_desc_html: str) -> Dict[str, List[Dict[str, str]]]:
        """
        Extrai as tabelas padronizadas do `long_description` da Jahu/Zydon:
        - Aplicações (Montadora | Veículo | Modelo | Início | Término)
        - Número Original (Seq | Código Original | Dt. Alteração)
        - Conversão (Seq | Fornecedor | Cód. Fornecedor)
        """
        sections: Dict[str, List[Dict[str, str]]] = {
            "aplicacoes": [],
            "originais": [],
            "conversoes": [],
        }
        if not long_desc_html:
            return sections

        # Cada bloco tem um cabeçalho em <div>TÍTULO</div> seguido de <table>...</table>
        block_pattern = re.compile(
            r"<div[^>]*>([^<]{3,60})</div>\s*<table[^>]*>(.*?)</table>",
            re.S | re.I,
        )

        for title_raw, table_html in block_pattern.findall(long_desc_html):
            title = html_lib.unescape(title_raw).strip().upper()
            trs = re.findall(r"<tr[^>]*>(.*?)</tr>", table_html, re.S | re.I)
            if len(trs) < 2:
                continue

            header_cells = re.findall(r"<th[^>]*>(.*?)</th>", trs[0], re.S | re.I)
            if not header_cells:
                header_cells = re.findall(r"<td[^>]*>(.*?)</td>", trs[0], re.S | re.I)
            headers = [cls._clean_cell(h).upper() for h in header_cells]
            if not headers:
                continue

            rows: List[Dict[str, str]] = []
            for tr in trs[1:]:
                tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
                if not tds:
                    continue
                values = [cls._clean_cell(td) for td in tds]
                rows.append(dict(zip(headers, values)))

            if "APLICA" in title:
                sections["aplicacoes"].extend(rows)
            elif "ORIGINAL" in title:
                sections["originais"].extend(rows)
            elif "CONVERS" in title:
                sections["conversoes"].extend(rows)

        return sections

    @staticmethod
    def _build_display_fields_map(display_fields: List[Dict[str, Any]]) -> Dict[str, List[str]]:
        """Converte `display_fields` em dicionário indexado pelo nome normalizado em maiúsculas."""
        mapping: Dict[str, List[str]] = {}
        for field in display_fields or []:
            name = str(field.get("display_name") or "").strip().upper()
            values = [str(v).strip() for v in (field.get("values") or []) if str(v).strip()]
            if name and values:
                mapping[name] = values
        return mapping

    # ------------------------------------------------------------------
    # Seleção do produto na busca (anti-fuzzy)
    # ------------------------------------------------------------------

    @classmethod
    def _selecionar_skus_busca(
        cls,
        items: List[Dict[str, Any]],
        rsc_chunks: Dict[str, str],
        cod_busca: str,
    ) -> Tuple[Optional[Tuple[str, Dict[str, Any]]], List[Dict[str, Any]]]:
        """
        Seleciona o produto principal com correspondência real para `cod_busca`, evitando
        falsos positivos do motor fuzzy da Zydon, e retorna também os demais itens que
        tiveram correspondência real (ex: múltiplas peças para o mesmo Código Original).
        """
        cod_clean = re.sub(r"[^A-Z0-9]", "", cod_busca.upper())
        if not cod_clean or not items:
            return None, []

        exact_matches: List[Tuple[str, Dict[str, Any]]] = []
        secondary_matches: List[Tuple[str, Dict[str, Any]]] = []

        for item in items:
            sku = str(item.get("sku") or item.get("id") or "").strip()
            if not sku:
                continue

            sku_clean = re.sub(r"[^A-Z0-9]", "", sku.upper())
            display_map = cls._build_display_fields_map(item.get("display_fields") or [])

            # Coleta códigos exibidos nos cards de busca ("Cód. ", "Cód. Jahu")
            card_codes: List[str] = []
            for k, vals in display_map.items():
                if "CÓD" in k or "COD" in k or "SKU" in k:
                    card_codes.extend(vals)
            card_codes_clean = [re.sub(r"[^A-Z0-9]", "", c.upper()) for c in card_codes]

            # Prioridade 1: match exato em SKU ou Código Fabricante/Jahu
            if sku_clean == cod_clean or cod_clean in card_codes_clean:
                exact_matches.append((sku, item))
                continue

            # Prioridade 2: match no long_description (Número Original ou Conversão) ou substring
            if cod_clean in sku_clean or any(cod_clean in c for c in card_codes_clean if c):
                secondary_matches.append((sku, item))
                continue

            ld_ref = str(item.get("long_description") or "")
            ld_html = rsc_chunks.get(ld_ref, ld_ref)
            if ld_html:
                ld_text_clean = re.sub(r"[^A-Z0-9]", "", cls._clean_cell(ld_html).upper())
                if cod_clean in ld_text_clean:
                    secondary_matches.append((sku, item))

        if exact_matches:
            principal = exact_matches[0]
            extras = [item for _, item in exact_matches[1:]]
            return principal, extras
        if secondary_matches:
            principal = secondary_matches[0]
            extras = [item for _, item in secondary_matches[1:]]
            return principal, extras
        return None, []

    # ------------------------------------------------------------------
    # Método principal (BaseProvider)
    # ------------------------------------------------------------------

    async def buscar(self, id_peca: str) -> List[Dict[str, Any]]:
        """
        Método obrigatório do BaseProvider. Realiza a busca assíncrona no portal b2b2.jahu.com.br.
        """
        if not id_peca:
            return []

        codigos_busca = self.normalizar_codigo(id_peca)
        resultados: List[Dict[str, Any]] = []

        async with httpx.AsyncClient(
            verify=False,
            follow_redirects=True,
            timeout=25.0,
            headers=self.headers,
        ) as client:
            try:
                sku_escolhido: Optional[str] = None
                search_item_fallback: Optional[Dict[str, Any]] = None
                extra_search_matches: List[Dict[str, Any]] = []

                # ----------------------------------------------------
                # PASSO 1: Discovery via /busca?q=<termo>
                # ----------------------------------------------------
                for cod in codigos_busca:
                    search_url = f"{self.BASE_URL}/busca?q={quote_plus(cod)}"
                    resp_search = await client.get(search_url)
                    if resp_search.status_code != 200:
                        logger.warning(
                            f"[Jahu b2b2] Busca retornou status {resp_search.status_code} para '{cod}'"
                        )
                        continue

                    flight_search = self._extrair_flight_payload(resp_search.text)
                    if not flight_search:
                        continue

                    rsc_search = self._parse_rsc_text_chunks(flight_search)
                    products_resp = self._extract_json_after_marker(
                        flight_search, '"productsResponse":'
                    )
                    items = (products_resp or {}).get("items") or []
                    logger.info(
                        f"[Jahu b2b2] Busca '{cod}' retornou {len(items)} item(ns) na página 1"
                    )

                    selected, extras = self._selecionar_skus_busca(items, rsc_search, cod)
                    if selected:
                        sku_escolhido, search_item_fallback = selected
                        extra_search_matches = extras
                        break

                # Fallback direto: se o termo for um SKU numérico puro e a busca não retornou match
                if not sku_escolhido:
                    cod_num = re.sub(r"[^0-9]", "", id_peca)
                    if cod_num and len(cod_num) >= 4 and cod_num == re.sub(r"[^A-Za-z0-9]", "", id_peca):
                        sku_escolhido = cod_num

                if not sku_escolhido:
                    logger.info(f"[Jahu b2b2] Nenhum produto correspondente encontrado para '{id_peca}'")
                    return []

                # ----------------------------------------------------
                # PASSO 2: Hydration via /produto/<sku>
                # ----------------------------------------------------
                prod_url = f"{self.BASE_URL}/produto/{quote_plus(sku_escolhido)}"
                resp_prod = await client.get(prod_url)
                if resp_prod.status_code != 200:
                    logger.warning(
                        f"[Jahu b2b2] Falha ao carregar detalhes de /produto/{sku_escolhido} "
                        f"(status={resp_prod.status_code})"
                    )
                    return []

                flight_prod = self._extrair_flight_payload(resp_prod.text)
                rsc_prod = self._parse_rsc_text_chunks(flight_prod)
                page_props = self._extract_json_after_marker(flight_prod, '{"product":{"id":')
                if not page_props or not isinstance(page_props.get("product"), dict):
                    logger.warning(
                        f"[Jahu b2b2] Objeto JSON do produto não encontrado em /produto/{sku_escolhido}"
                    )
                    return []

                product: Dict[str, Any] = page_props["product"]
                similar_products: List[Dict[str, Any]] = page_props.get("similarProducts") or []

                cd_prod = str(product.get("sku") or product.get("id") or sku_escolhido).strip()
                ds_prod = str(product.get("name") or "").strip()
                short_desc = str(product.get("short_description") or "").strip()
                display_map = self._build_display_fields_map(product.get("display_fields") or [])

                brand_name = str(
                    product.get("brand")
                    or (display_map.get("MARCA") or [""])[0]
                    or "JAHU"
                ).strip().upper()

                ref_forn = (
                    (display_map.get("CÓD. FABRICANTE") or display_map.get("COD. FABRICANTE") or [""])[0]
                ).strip()
                ncm = (display_map.get("NCM") or [""])[0].strip()
                observacao_field = " | ".join(display_map.get("OBSERVAÇÃO") or display_map.get("OBSERVACAO") or [])
                info_ad = observacao_field or short_desc
                multiplo = (
                    (display_map.get("MÚLTIPLO") or display_map.get("MULTIPLO") or [""])[0]
                    or str(product.get("multiple_for_sale") or "")
                ).strip()
                ean_gtin = str(product.get("ean_gtin") or "").strip()

                # Resolve o HTML de long_description APENAS do produto principal
                ld_ref = str(product.get("long_description") or "")
                long_desc_html = rsc_prod.get(ld_ref, ld_ref if "<" in ld_ref else "")
                sections = self._parse_html_sections(long_desc_html)

                # ----------------------------------------------------
                # PASSO 3: Galeria de Imagens (URLs públicas Zydon)
                # ----------------------------------------------------
                images_list: List[str] = []
                for img in product.get("images") or []:
                    if isinstance(img, dict):
                        url_img = str(img.get("resource_file_url") or "").strip()
                        if url_img and url_img not in images_list:
                            images_list.append(url_img)

                if not images_list and search_item_fallback:
                    fallback_img = str(search_item_fallback.get("main_image") or "").strip()
                    if fallback_img:
                        images_list.append(fallback_img)

                image_url = images_list[0] if images_list else ""

                # ----------------------------------------------------
                # PASSO 4: Código Principal, Originais, Conversões e Similares
                # ----------------------------------------------------
                is_outra_marca = bool(brand_name and brand_name != "JAHU" and ref_forn)
                codigo_principal = ref_forn.upper() if is_outra_marca else cd_prod

                # 4.1 Códigos Originais (display_fields + tabela HTML Número Original)
                originais_seen = set()
                original_lines: List[str] = []

                def _add_original(raw_val: str) -> None:
                    for piece in re.split(r"[\n;,/]+", raw_val or ""):
                        c = piece.strip()
                        c_norm = re.sub(r"[^A-Z0-9]", "", c.upper())
                        if c and c_norm and c_norm not in originais_seen:
                            originais_seen.add(c_norm)
                            original_lines.append(f"ORIGINAL: {c}")

                for val in display_map.get("CÓD. ORIGINAL") or display_map.get("COD. ORIGINAL") or []:
                    _add_original(val)

                for row_orig in sections["originais"]:
                    cod_orig = (
                        row_orig.get("CÓDIGO ORIGINAL")
                        or row_orig.get("CODIGO ORIGINAL")
                        or ""
                    ).strip()
                    if cod_orig:
                        _add_original(cod_orig)

                # 4.2 Referências Cruzadas (própria marca, tabela Conversão e similarProducts)
                ref_str_parts: List[str] = []
                refs_seen = set()

                def _add_ref(label: str, code: str) -> None:
                    lbl = label.strip().upper()
                    cod_v = code.strip()
                    if not lbl or not cod_v:
                        return
                    key = f"{lbl}:{re.sub(r'[^A-Z0-9]', '', cod_v.upper())}"
                    if key not in refs_seen:
                        refs_seen.add(key)
                        ref_str_parts.append(f"{lbl}: {cod_v}")

                # Se for marca distribuída pela Jahu (ex: AXIOS: LT70139) OU se o usuário pesquisou
                # por outro código que não seja o próprio código Jahu (ex: código original 90530731),
                # inclui também `JAHU: <sku>` nas referências de similares.
                id_peca_clean = re.sub(r"[^A-Z0-9]", "", id_peca.upper()).lstrip("0")
                cd_prod_clean = re.sub(r"[^A-Z0-9]", "", cd_prod.upper()).lstrip("0")
                ref_forn_clean = re.sub(r"[^A-Z0-9]", "", ref_forn.upper()).lstrip("0")
                pesquisou_codigo_jahu = (
                    not is_outra_marca
                    and id_peca_clean in {c for c in (cd_prod_clean, ref_forn_clean) if c}
                )
                if cd_prod and (is_outra_marca or not pesquisou_codigo_jahu):
                    _add_ref("JAHU", cd_prod)

                if ref_forn and brand_name:
                    if re.sub(r"[^A-Z0-9]", "", ref_forn.upper()) != re.sub(r"[^A-Z0-9]", "", cd_prod.upper()):
                        _add_ref(brand_name, ref_forn.upper())

                # Tabela HTML de Conversão (Fornecedor | Cód. Fornecedor)
                for row_conv in sections["conversoes"]:
                    forn_conv = (row_conv.get("FORNECEDOR") or "").strip().upper()
                    cod_conv = (
                        row_conv.get("CÓD. FORNECEDOR")
                        or row_conv.get("COD. FORNECEDOR")
                        or ""
                    ).strip()
                    if forn_conv and cod_conv:
                        _add_ref(forn_conv, cod_conv)

                # Similares nativos retornados em `similarProducts` + demais matches reais da busca
                # (ex: quando um Código Original retorna múltiplas peças Jahu/terceiras)
                for sim in list(similar_products) + list(extra_search_matches):
                    if not isinstance(sim, dict):
                        continue
                    sim_sku = str(sim.get("sku") or sim.get("id") or "").strip()
                    if not sim_sku or sim_sku == cd_prod:
                        continue
                    _add_ref("JAHU", sim_sku)

                    sim_brand = str(sim.get("brand") or "JAHU").strip().upper()
                    sim_df = self._build_display_fields_map(sim.get("display_fields") or [])
                    sim_ref = (
                        (
                            sim_df.get("CÓD. FABRICANTE")
                            or sim_df.get("COD. FABRICANTE")
                            or sim_df.get("CÓD.")
                            or sim_df.get("COD.")
                            or [""]
                        )[0]
                    ).strip().upper()
                    if sim_ref and (
                        sim_brand != "JAHU"
                        or re.sub(r"[^A-Z0-9]", "", sim_ref).lstrip("0")
                        != re.sub(r"[^A-Z0-9]", "", sim_sku.upper()).lstrip("0")
                    ):
                        _add_ref(sim_brand, sim_ref)

                all_refs = original_lines + ref_str_parts
                references_combined = " | ".join(all_refs)

                # ----------------------------------------------------
                # PASSO 5: Ficha Técnica Estendida
                # ----------------------------------------------------
                ficha_tecnica: Dict[str, Any] = {
                    "NCM": ncm,
                    "REF_FORNECEDOR": ref_forn,
                    "INFO_ADICIONAL": info_ad,
                }
                if multiplo:
                    ficha_tecnica["MULTIPLO"] = multiplo
                if ean_gtin:
                    ficha_tecnica["CODIGO_BARRAS"] = ean_gtin
                if product.get("product_weight") is not None:
                    ficha_tecnica["PESO"] = str(product.get("product_weight"))
                w = product.get("product_width")
                h = product.get("product_height")
                d = product.get("product_depth")
                if any(v is not None for v in (w, h, d)):
                    ficha_tecnica["DIMENSOES_CM"] = f"{w or 0}x{h or 0}x{d or 0}"

                # ----------------------------------------------------
                # PASSO 6: Formatação das Aplicações + Pré-Parser de Motorização
                # ----------------------------------------------------
                apps_list = sections["aplicacoes"]

                if not apps_list:
                    app_data = {
                        "marca": brand_name,
                        "codigo": codigo_principal,
                        "montadora": "",
                        "modelo": ds_prod,
                        "versao": "",
                        "motor": "",
                        "configuracao_motor": "",
                        "ano_inicio": "",
                        "ano_fim": "",
                        "descricao_produto": ds_prod,
                        "observacao": info_ad,
                        "imagem": image_url,
                        "imagens": images_list,
                        "referencias": references_combined,
                        "ficha_tecnica": ficha_tecnica,
                    }
                    resultados.append(self.formatar_resultado(app_data))
                else:
                    norm_cache: Dict[str, Tuple[str, str]] = {}

                    for app in apps_list:
                        montadora_raw = app.get("MONTADORA", "").strip()
                        veiculo_raw = (app.get("VEÍCULO") or app.get("VEICULO") or "").strip()
                        modelo_raw = app.get("MODELO", "").strip()
                        de_raw = (app.get("INÍCIO") or app.get("INICIO") or app.get("DE") or "").strip()
                        ate_raw = (
                            app.get("TÉRMINO")
                            or app.get("TERMINO")
                            or app.get("ATÉ")
                            or app.get("ATE")
                            or ""
                        ).strip()

                        if not montadora_raw and not veiculo_raw:
                            continue

                        cache_key = f"{montadora_raw}|{veiculo_raw}"

                        # Pré-extração de motorização usando o serviço oficial
                        motor_extraido = ""
                        config_extraida = ""
                        versao_limpa = modelo_raw

                        if modelo_raw:
                            try:
                                m_p, c_p, residuo = normalization_service.extrair_motorizacao(modelo_raw)
                                if m_p or c_p:
                                    motor_extraido = m_p
                                    config_extraida = c_p
                                    versao_limpa = residuo
                            except Exception as ext_err:
                                logger.warning(
                                    f"[Jahu b2b2] Falha ao pré-extrair motor para '{modelo_raw}': {ext_err}"
                                )

                        app_data = {
                            "marca": brand_name,
                            "codigo": codigo_principal,
                            "montadora": montadora_raw,
                            "modelo": veiculo_raw,
                            "versao": versao_limpa,
                            "motor": motor_extraido,
                            "configuracao_motor": config_extraida,
                            "ano_inicio": de_raw,
                            "ano_fim": ate_raw,
                            "descricao_produto": ds_prod,
                            "observacao": info_ad,
                            "imagem": image_url,
                            "imagens": images_list,
                            "referencias": references_combined,
                            "ficha_tecnica": ficha_tecnica,
                        }

                        if cache_key in norm_cache:
                            montadora_padronizada, modelo_fipe = norm_cache[cache_key]
                            app_data["montadora"] = montadora_padronizada
                            app_data["modelo"] = modelo_fipe
                            resultados.append(self.formatar_resultado(app_data, skip_automaker=True))
                        else:
                            res_formatado = self.formatar_resultado(app_data)
                            norm_cache[cache_key] = (res_formatado["veiculo"], res_formatado["modelo"])
                            resultados.append(res_formatado)

                if resultados:
                    raw_payload = {
                        "product": product,
                        "similarProducts_count": len(similar_products),
                        "similarProducts_skus": [
                            str(s.get("sku") or s.get("id")) for s in similar_products if isinstance(s, dict)
                        ],
                        "sections_parsed": {
                            "aplicacoes": len(sections["aplicacoes"]),
                            "originais": len(sections["originais"]),
                            "conversoes": len(sections["conversoes"]),
                        },
                    }
                    resultados[0]["raw_response"] = json.dumps(raw_payload, indent=2, ensure_ascii=False)
                    return resultados

            except Exception as e:
                logger.error(f"[Jahu b2b2] Erro inesperado ao processar busca por '{id_peca}': {repr(e)}")

        return resultados
