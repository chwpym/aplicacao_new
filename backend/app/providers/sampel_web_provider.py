import asyncio
import json
import re
from typing import Any, Dict, List
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from app.providers.base_provider import BaseProvider


class SampelWebProvider(BaseProvider):
    """
    Provedor nativo para o catálogo oficial da Sampel (https://www.sampel.com.br).
    Arquitetura Discovery-Hydration via SSR HTML:
      1. Discovery: GET /produtos?q={codigo} -> captura cards/links /produtos/{SKU}
      2. Hydration: GET /produtos/{SKU} -> extrai JSON-LD, #pan-apl, #pan-ficha, #pan-oem, #pan-desc e imagens.
    """

    BASE_URL = "https://www.sampel.com.br"
    MAX_PRODUCTS = 5

    # Sufixos de segmento de veículo que o site concatena no final do texto da aplicação
    VEHICLE_SEGMENT_RE = re.compile(
        r"(?:\s*[·•\-–]\s*)?\b("
        r"CARROS|SUV|SUVS|UTILIT[ÁA]RIOS|CAMINH[ÕO]ES|PICK-?UPS?|VANS?|"
        r"LEVES|PESADOS|COMERCIAIS|MOTOS|AGR[ÍI]COLA|ÔNIBUS|ONIBUS"
        r")\b\s*$",
        re.IGNORECASE,
    )

    def __init__(self, config: Dict[str, Any]):
        if not config.get("nome"):
            config["nome"] = "SAMPEL (Site Oficial)"
        self.config = config
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        }

    async def buscar(self, part_id: str) -> List[Dict[str, Any]]:
        codigo_limpo = (part_id or "").strip()
        if not codigo_limpo:
            return []

        async with httpx.AsyncClient(
            follow_redirects=True, timeout=15.0, headers=self.headers
        ) as client:
            try:
                # 1. Discovery via página de busca
                search_url = f"{self.BASE_URL}/produtos?q={quote(codigo_limpo, safe='')}"
                resp = await client.get(search_url)
                if resp.status_code != 200:
                    return []

                soup = BeautifulSoup(resp.text, "html.parser")
                product_links = self._extract_product_links(soup, codigo_limpo)

                # Fallback: tentar acesso direto /produtos/{codigo} se a busca não retornou cards
                if not product_links:
                    direct_url = f"{self.BASE_URL}/produtos/{quote(codigo_limpo, safe='')}"
                    direct_resp = await client.get(direct_url)
                    if direct_resp.status_code == 200:
                        return self._parse_product_page(direct_resp.text, codigo_limpo)
                    return []

                # 2. Hydration paralela (limitada a MAX_PRODUCTS para performance)
                target_links = product_links[: self.MAX_PRODUCTS]
                tasks = [
                    self._fetch_and_parse(client, link, codigo_limpo)
                    for link in target_links
                ]
                pages_results = await asyncio.gather(*tasks, return_exceptions=True)

                resultados: List[Dict[str, Any]] = []
                for res in pages_results:
                    if isinstance(res, list):
                        resultados.extend(res)

                return resultados

            except Exception as e:
                print(f"[SAMPEL WEB] Erro ao buscar {part_id}: {e}")
                return []

    def _extract_product_links(self, soup: BeautifulSoup, query: str) -> List[str]:
        """Extrai URLs de produtos dos cards da busca, priorizando match exato de SKU."""
        seen: List[str] = []
        for card in soup.select(".card"):
            a_tag = card.select_one('a[href^="/produtos/"]')
            if not a_tag:
                continue
            href = (a_tag.get("href") or "").split("?")[0].strip()
            if href and href.startswith("/produtos/") and href not in seen:
                seen.append(href)

        # Prioriza match exato do SKU se existir
        q_norm = re.sub(r"[^A-Za-z0-9]", "", query).upper()
        exact = [
            href
            for href in seen
            if re.sub(r"[^A-Za-z0-9]", "", href.rsplit("/", 1)[-1]).upper() == q_norm
        ]
        if exact:
            others = [h for h in seen if h not in exact]
            return exact + others
        return seen

    async def _fetch_and_parse(
        self, client: httpx.AsyncClient, rel_path: str, fallback_code: str
    ) -> List[Dict[str, Any]]:
        url = rel_path if rel_path.startswith("http") else f"{self.BASE_URL}{rel_path}"
        resp = await client.get(url)
        if resp.status_code != 200:
            return []
        sku_from_url = rel_path.rstrip("/").rsplit("/", 1)[-1]
        return self._parse_product_page(resp.text, sku_from_url or fallback_code)

    def _parse_product_page(self, html: str, fallback_code: str) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")

        # 1. JSON-LD (metadados estruturados do produto)
        json_ld = self._extract_json_ld(soup)

        # 2. Ficha técnica (#pan-ficha dl.specs)
        ficha_tecnica = self._extract_ficha_tecnica(soup)

        # 3. Código Sampel, OEM e Referências cruzadas (#pan-oem .codebox)
        codigo_sampel, oem_list, cross_list = self._extract_codes(soup)
        codigo_final = (
            codigo_sampel
            or (json_ld.get("sku") if isinstance(json_ld, dict) else "")
            or fallback_code
        ).strip()

        if json_ld and not ficha_tecnica.get("CÓDIGO DE BARRAS") and json_ld.get("gtin13"):
            ficha_tecnica["CÓDIGO DE BARRAS"] = str(json_ld["gtin13"]).strip()

        # Monta lista de referências no padrão "MARCA: CODIGO" exigido pelo clipboard.ts
        refs: List[str] = []
        for oem in oem_list:
            if ":" in oem:
                refs.append(oem)
            else:
                refs.append(f"ORIGINAL: {oem}")
        for cross in cross_list:
            if ":" in cross:
                refs.append(cross)
            else:
                refs.append(f"SIMILAR: {cross}")
        referencias_str = " | ".join(refs)

        # 4. Descrição do produto e observação
        descricao_produto = self._extract_descricao(soup, json_ld, codigo_final)
        observacao = self._extract_observacao(soup)

        # 5. Posição e Lado (da ficha técnica)
        posicao = ficha_tecnica.get("POSIÇÃO", "") or ficha_tecnica.get("POSICAO", "")
        lado = ficha_tecnica.get("LADO", "")

        # 6. Imagens (excluindo produtos relacionados e logos)
        imagens = self._extract_images(soup, json_ld)
        imagem_principal = imagens[0] if imagens else ""

        # 7. Aplicações (#pan-apl #apl-list .mk)
        aplicacoes_raw = self._extract_aplicacoes(soup)

        resultados: List[Dict[str, Any]] = []
        if aplicacoes_raw:
            for app in aplicacoes_raw:
                item = {
                    "marca_peca": "SAMPEL",
                    "provedor": self.config.get("nome", "SAMPEL (Site Oficial)"),
                    "codigo": codigo_final,
                    "montadora": app["montadora"],
                    "modelo": app["modelo"],
                    "versao": app["versao"],
                    "motor": "",
                    "ano_inicio": app["ano_inicio"],
                    "ano_fim": app["ano_fim"],
                    "posicao": posicao,
                    "lado": lado,
                    "observacao": observacao,
                    "descricao_produto": descricao_produto,
                    "imagem": imagem_principal,
                    "imagens": imagens,
                    "referencias": referencias_str,
                    "ficha_tecnica": ficha_tecnica,
                }
                resultados.append(self.formatar_resultado(item))
        else:
            # Fallback se o produto não tiver tabela de aplicações
            item = {
                "marca_peca": "SAMPEL",
                "provedor": self.config.get("nome", "SAMPEL (Site Oficial)"),
                "codigo": codigo_final,
                "montadora": "UNIVERSAL",
                "modelo": descricao_produto or codigo_final,
                "versao": "",
                "motor": "",
                "ano_inicio": "",
                "ano_fim": "",
                "posicao": posicao,
                "lado": lado,
                "observacao": observacao,
                "descricao_produto": descricao_produto,
                "imagem": imagem_principal,
                "imagens": imagens,
                "referencias": referencias_str,
                "ficha_tecnica": ficha_tecnica,
            }
            resultados.append(self.formatar_resultado(item, skip_automaker=True))

        return resultados

    def _extract_json_ld(self, soup: BeautifulSoup) -> Dict[str, Any]:
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or "{}")
                if isinstance(data, dict) and data.get("@type") == "Product":
                    return data
            except Exception:
                continue
        return {}

    def _extract_ficha_tecnica(self, soup: BeautifulSoup) -> Dict[str, str]:
        ficha: Dict[str, str] = {}
        dl = soup.select_one("#pan-ficha dl.specs")
        if not dl:
            return ficha
        dts = dl.find_all("dt")
        dds = dl.find_all("dd")
        for dt, dd in zip(dts, dds):
            k = dt.get_text(" ", strip=True).upper()
            v = dd.get_text(" ", strip=True)
            if k and v and v not in ("—", "-"):
                ficha[k] = v
        return ficha

    def _extract_codes(self, soup: BeautifulSoup):
        codigo_sampel = ""
        oem_list: List[str] = []
        cross_list: List[str] = []

        codebox = soup.select_one("#pan-oem .codebox") or soup.select_one(".codebox")
        if not codebox:
            return codigo_sampel, oem_list, cross_list

        for block in codebox.find_all("div", recursive=False):
            label_el = block.find("span")
            val_el = block.find("b")
            if not label_el or not val_el:
                continue
            label = label_el.get_text(" ", strip=True).lower()
            spans = [s.get_text(" ", strip=True) for s in val_el.find_all("span")]
            values = [v for v in spans if v and v not in ("—", "-")]
            if not values:
                raw = val_el.get_text(" ", strip=True)
                if raw and raw not in ("—", "-"):
                    values = [raw]

            if "sampel" in label and values:
                codigo_sampel = values[0]
            elif "oem" in label:
                oem_list.extend(values)
            elif "cruzada" in label or "refer" in label:
                cross_list.extend(values)

        return codigo_sampel, oem_list, cross_list

    def _extract_descricao(
        self, soup: BeautifulSoup, json_ld: Dict[str, Any], codigo: str
    ) -> str:
        name = (json_ld.get("name") or "").strip() if isinstance(json_ld, dict) else ""
        if name:
            # Remove o código repetido no final do nome (ex: "Bieleta ... SK3248")
            if codigo and name.upper().endswith(codigo.upper()):
                name = name[: -len(codigo)].strip(" -–")
            return name

        h1 = soup.select_one("h1")
        if h1:
            txt = h1.get_text(" ", strip=True)
            # Remove sufixo " para Cobalt 2012–2022"
            txt = re.split(r"\s+para\s+", txt, maxsplit=1, flags=re.IGNORECASE)[0].strip()
            return txt
        return ""

    def _extract_observacao(self, soup: BeautifulSoup) -> str:
        pan_desc = soup.select_one("#pan-desc")
        if not pan_desc:
            return ""
        # Captura apenas avisos explícitos ("Atenção: ...") para não poluir com texto marketing
        for p in pan_desc.find_all("p"):
            txt = p.get_text(" ", strip=True)
            if txt.lower().startswith(("atenção", "atencao", "obs", "importante")):
                return txt
        return ""

    def _extract_images(
        self, soup: BeautifulSoup, json_ld: Dict[str, Any]
    ) -> List[str]:
        imagens: List[str] = []

        # Clona/filtra apenas imagens fora de #relacionados e fora de header/footer
        main = soup.select_one("main") or soup
        related = main.select_one("#relacionados")
        related_srcs = set()
        if related:
            for img in related.select("img"):
                src = img.get("src")
                if src:
                    related_srcs.add(src)

        for img in main.select("img"):
            src = (img.get("src") or "").strip()
            if not src or src in related_srcs:
                continue
            if "logo-sampel" in src.lower() or src.endswith(".svg"):
                continue
            full_url = src if src.startswith("http") else f"{self.BASE_URL}{src}"
            if full_url not in imagens:
                imagens.append(full_url)

        # Fallback via JSON-LD
        if not imagens and isinstance(json_ld, dict) and json_ld.get("image"):
            ld_img = json_ld["image"]
            if isinstance(ld_img, str):
                full_url = (
                    ld_img if ld_img.startswith("http") else f"{self.BASE_URL}{ld_img}"
                )
                imagens.append(full_url)
            elif isinstance(ld_img, list):
                for u in ld_img:
                    if isinstance(u, str):
                        full_url = (
                            u if u.startswith("http") else f"{self.BASE_URL}{u}"
                        )
                        if full_url not in imagens:
                            imagens.append(full_url)

        return imagens

    def _extract_aplicacoes(self, soup: BeautifulSoup) -> List[Dict[str, str]]:
        aplicacoes: List[Dict[str, str]] = []
        apl_list = soup.select_one("#apl-list")
        if not apl_list:
            return aplicacoes

        for mk in apl_list.select("div.mk"):
            h2 = mk.find("h2")
            montadora = h2.get_text(" ", strip=True) if h2 else ""
            if not montadora:
                continue

            for li in mk.select("ul > li"):
                spans = li.find_all("span", recursive=False)
                if not spans:
                    continue

                info_span = spans[0]
                b_tag = info_span.find("b")
                modelo = b_tag.get_text(" ", strip=True) if b_tag else ""

                # Texto completo do primeiro span sem o modelo
                full_text = info_span.get_text(" ", strip=True)
                detalhe = full_text
                if modelo and detalhe.lower().startswith(modelo.lower()):
                    detalhe = detalhe[len(modelo) :].strip()
                detalhe = detalhe.lstrip("–-·• ").strip()
                # Remove sufixo de segmento (ex: "· CARROS", "SUV", "CARROS")
                detalhe = self.VEHICLE_SEGMENT_RE.sub("", detalhe).strip(" ·•–-")

                # Anos (<span class="yr">2012 / 2022</span> ou "2017 / ...")
                yr_span = li.select_one("span.yr")
                ano_inicio, ano_fim = self._parse_years(
                    yr_span.get_text(" ", strip=True) if yr_span else ""
                )

                if modelo:
                    aplicacoes.append(
                        {
                            "montadora": montadora,
                            "modelo": modelo,
                            "versao": detalhe,
                            "ano_inicio": ano_inicio,
                            "ano_fim": ano_fim,
                        }
                    )

        return aplicacoes

    def _parse_years(self, yr_text: str):
        if not yr_text:
            return "", ""
        parts = [p.strip() for p in re.split(r"[/\-–]", yr_text, maxsplit=1)]
        ano_ini = ""
        ano_fim = ""
        if len(parts) >= 1:
            m_ini = re.search(r"\b(19\d{2}|20\d{2})\b", parts[0])
            if m_ini:
                ano_ini = m_ini.group(1)
        if len(parts) >= 2:
            if "..." in parts[1] or "em diante" in parts[1].lower():
                ano_fim = ""
            else:
                m_fim = re.search(r"\b(19\d{2}|20\d{2})\b", parts[1])
                if m_fim:
                    ano_fim = m_fim.group(1)
        return ano_ini, ano_fim
