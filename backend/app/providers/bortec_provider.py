import asyncio
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup

from app.providers.base_provider import BaseProvider


class BortecProvider(BaseProvider):
    """
    Provedor nativo para o catálogo oficial da Bortec Autopeças (https://bortec.com.br/catalogo/).

    Arquitetura Discovery-Hydration:
      1. Discovery: Obtém o contexto JetSmartFilters de /catalogo/ (cacheado com TTL + auto-refresh)
         e realiza busca via POST /wp-admin/admin-ajax.php (_meta_query_bortec_busca_geral|search),
         suportando código Bortec, código original (OEM), código equivalente e veículo.
         Inclui fallback direto em /produtos/{slug}/ caso o AJAX não retorne resultados.
      2. Hydration: Acessa em paralelo a página SSR de cada produto (/produtos/{slug}/) e extrai:
         - Código (H1) e categoria/descrição
         - Imagem em resolução original
         - Dados Técnicos (pares h3 + p do bloco "Dados Técnicos")
         - Veículos Compatíveis (tabela jet-dynamic-table com mapeamento dinâmico de colunas)
         - Referências Equivalentes + Códigos Originais por aplicação
    """

    BASE_URL = "https://bortec.com.br"
    CATALOG_URL = f"{BASE_URL}/catalogo/"
    AJAX_URL = f"{BASE_URL}/wp-admin/admin-ajax.php"
    MAX_PRODUCTS = 5
    SETTINGS_TTL_SECONDS = 600  # 10 minutos

    # Cache compartilhado do contexto JetSmartFilters para evitar GET /catalogo/ a cada busca
    _jsf_cache: Optional[Dict[str, Any]] = None
    _jsf_cache_ts: float = 0.0
    _jsf_lock: Optional[asyncio.Lock] = None

    CATEGORY_MAP = {
        "barras-axiais": "BARRA AXIAL",
        "barra-axial": "BARRA AXIAL",
        "bieletas": "BIELETA",
        "bieleta": "BIELETA",
        "pivos": "PIVÔ DE SUSPENSÃO",
        "pivo": "PIVÔ DE SUSPENSÃO",
        "terminais": "TERMINAL DE DIREÇÃO",
        "terminais-de-direcao": "TERMINAL DE DIREÇÃO",
        "bracos-axiais": "BRAÇO AXIAL",
        "bracos-oscilantes": "BRAÇO OSCILANTE",
        "bandejas": "BANDEJA DE SUSPENSÃO",
    }

    def __init__(self, config: Dict[str, Any]):
        if not config.get("nome"):
            config["nome"] = "BORTEC"
        self.config = config
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
        }

    @classmethod
    def _get_lock(cls) -> asyncio.Lock:
        if cls._jsf_lock is None:
            cls._jsf_lock = asyncio.Lock()
        return cls._jsf_lock

    @staticmethod
    def _flatten_php(obj: Any, prefix: str = "") -> Dict[str, str]:
        """Serializa dicts/lists aninhados para o formato PHP application/x-www-form-urlencoded."""
        items: Dict[str, str] = {}
        if isinstance(obj, dict):
            for k, v in obj.items():
                nk = f"{prefix}[{k}]" if prefix else str(k)
                items.update(BortecProvider._flatten_php(v, nk))
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                nk = f"{prefix}[{i}]"
                items.update(BortecProvider._flatten_php(v, nk))
        elif isinstance(obj, bool):
            items[prefix] = "true" if obj else "false"
        elif obj is not None:
            items[prefix] = str(obj)
        return items

    async def _get_jsf_context(
        self, client: httpx.AsyncClient, force_refresh: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Obtém (ou reutiliza do cache) o objeto JetSmartFilterSettings da página /catalogo/."""
        now = time.monotonic()
        if (
            not force_refresh
            and self._jsf_cache is not None
            and (now - self._jsf_cache_ts) < self.SETTINGS_TTL_SECONDS
        ):
            return self._jsf_cache

        async with self._get_lock():
            now = time.monotonic()
            if (
                not force_refresh
                and self._jsf_cache is not None
                and (now - self._jsf_cache_ts) < self.SETTINGS_TTL_SECONDS
            ):
                return self._jsf_cache

            resp = await client.get(self.CATALOG_URL)
            if resp.status_code != 200:
                return None

            match = re.search(
                r"var\s+JetSmartFilterSettings\s*=\s*(\{.*?\});",
                resp.text,
                re.S,
            )
            if not match:
                return None

            cfg = json.loads(match.group(1))
            defaults = (
                cfg.get("queries", {})
                .get("epro-loop-builder", {})
                .get("catalogo-bortec", {})
            )
            settings = (
                cfg.get("settings", {})
                .get("epro-loop-builder", {})
                .get("catalogo-bortec", {})
            )
            props = (
                cfg.get("props", {})
                .get("epro-loop-builder", {})
                .get("catalogo-bortec", {})
            )
            if not defaults or not settings:
                return None

            ctx = {"defaults": defaults, "settings": settings, "props": props}
            BortecProvider._jsf_cache = ctx
            BortecProvider._jsf_cache_ts = time.monotonic()
            return ctx

    async def _search_ajax(
        self, client: httpx.AsyncClient, term: str
    ) -> Optional[Dict[str, Any]]:
        """Executa a busca AJAX no JetSmartFilters com auto-renovação de assinatura se expirar."""
        for attempt in range(2):
            ctx = await self._get_jsf_context(client, force_refresh=(attempt > 0))
            if not ctx:
                return None

            payload: Dict[str, str] = {
                "action": "jet_smart_filters",
                "provider": "epro-loop-builder/catalogo-bortec",
                "query[_meta_query_bortec_busca_geral|search]": term,
                "paged": "1",
            }
            payload.update(self._flatten_php(ctx["defaults"], "defaults"))
            payload.update(self._flatten_php(ctx["settings"], "settings"))
            payload.update(self._flatten_php(ctx["props"], "props"))

            ajax_headers = {
                **self.headers,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": self.BASE_URL,
                "Referer": self.CATALOG_URL,
            }
            resp = await client.post(self.AJAX_URL, data=payload, headers=ajax_headers)
            if resp.status_code != 200:
                return None

            try:
                data = resp.json()
            except Exception:
                return None

            # Se pagination veio preenchido, a assinatura foi aceita pelo servidor
            if isinstance(data, dict) and data.get("pagination") is not None:
                return data

        return None

    def _build_search_terms(self, part_id: str) -> List[str]:
        """Gera variações controladas do código para maximizar taxa de acerto na busca."""
        raw = (part_id or "").strip()
        if not raw:
            return []

        terms: List[str] = [raw]
        compact = re.sub(r"[\s\-._/]+", "", raw)
        if compact and compact.lower() != raw.lower():
            terms.append(compact)

        # Ex: "BA8550" -> "BA 8550"
        spaced = re.sub(r"^([A-Za-z]+)(\d+)$", r"\1 \2", compact)
        if spaced and spaced.lower() not in [t.lower() for t in terms]:
            terms.append(spaced)

        return terms

    def _extract_cards_from_ajax(
        self, html_content: str, query: str
    ) -> List[Dict[str, str]]:
        """Extrai URLs e metadados dos cards retornados no campo 'content' do AJAX."""
        if not html_content:
            return []

        soup = BeautifulSoup(html_content, "html.parser")
        cards: List[Dict[str, str]] = []
        seen_urls = set()

        for item in soup.select(".e-loop-item, [data-elementor-type='loop-item']"):
            a_tag = item.select_one('a[href*="/produtos/"]')
            if not a_tag:
                continue
            href = (a_tag.get("href") or "").split("?")[0].strip()
            if not href or href in seen_urls:
                continue
            seen_urls.add(href)

            # Categoria a partir das classes do item (ex: categoria_produto-barras-axiais)
            cat_slug = ""
            for cls in item.get("class", []):
                if cls.startswith("categoria_produto-"):
                    cat_slug = cls.replace("categoria_produto-", "", 1).strip().lower()
                    break

            title_el = item.select_one("h3, h2, .e-heading-base")
            title = title_el.get_text(" ", strip=True) if title_el else ""

            img_el = item.select_one("img")
            img_url = self._best_image_url(img_el) if img_el else ""

            cards.append(
                {
                    "url": href,
                    "title": title,
                    "categoria_slug": cat_slug,
                    "imagem_card": img_url,
                }
            )

        # Fallback caso o loop não use .e-loop-item
        if not cards:
            for a_tag in soup.select('a[href*="/produtos/"]'):
                href = (a_tag.get("href") or "").split("?")[0].strip()
                if href and href not in seen_urls:
                    seen_urls.add(href)
                    cards.append(
                        {
                            "url": href,
                            "title": a_tag.get_text(" ", strip=True),
                            "categoria_slug": "",
                            "imagem_card": "",
                        }
                    )

        # Prioriza match exato do código (ex: BA 8550 / BA8550)
        q_norm = re.sub(r"[^A-Za-z0-9]", "", query).upper()
        exact = []
        others = []
        for card in cards:
            slug = card["url"].rstrip("/").rsplit("/", 1)[-1]
            slug_norm = re.sub(r"[^A-Za-z0-9]", "", slug).upper()
            title_norm = re.sub(r"[^A-Za-z0-9]", "", card["title"]).upper()
            if q_norm and (slug_norm == q_norm or title_norm == q_norm):
                exact.append(card)
            else:
                others.append(card)

        return exact + others

    async def buscar(self, part_id: str) -> List[Dict[str, Any]]:
        codigo_limpo = (part_id or "").strip()
        if not codigo_limpo:
            return []

        async with httpx.AsyncClient(
            follow_redirects=True, timeout=20.0, headers=self.headers
        ) as client:
            try:
                cards: List[Dict[str, str]] = []

                # 1. Discovery via JetSmartFilters AJAX
                for term in self._build_search_terms(codigo_limpo):
                    ajax_data = await self._search_ajax(client, term)
                    if ajax_data and ajax_data.get("content"):
                        cards = self._extract_cards_from_ajax(
                            ajax_data["content"], codigo_limpo
                        )
                        if cards:
                            break

                # Fallback: acesso direto pela URL /produtos/{slug}/ (ex: ba-8550)
                if not cards:
                    slug_candidate = re.sub(
                        r"[^a-z0-9]+", "-", codigo_limpo.lower()
                    ).strip("-")
                    if slug_candidate:
                        direct_url = f"{self.BASE_URL}/produtos/{slug_candidate}/"
                        direct_resp = await client.get(direct_url)
                        if (
                            direct_resp.status_code == 200
                            and "jet-dynamic-table" in direct_resp.text
                        ):
                            return self._parse_product_page(
                                direct_resp.text,
                                fallback_code=codigo_limpo,
                                categoria_slug="",
                                imagem_card="",
                            )
                    return []

                # 2. Hydration paralela (limitada a MAX_PRODUCTS)
                target_cards = cards[: self.MAX_PRODUCTS]
                tasks = [
                    self._fetch_and_parse(client, card, codigo_limpo)
                    for card in target_cards
                ]
                pages_results = await asyncio.gather(*tasks, return_exceptions=True)

                resultados: List[Dict[str, Any]] = []
                for res in pages_results:
                    if isinstance(res, list):
                        resultados.extend(res)

                return resultados

            except Exception as e:
                print(f"[BORTEC] Erro ao buscar {part_id}: {e}")
                return []

    async def _fetch_and_parse(
        self,
        client: httpx.AsyncClient,
        card: Dict[str, str],
        fallback_code: str,
    ) -> List[Dict[str, Any]]:
        url = card["url"]
        resp = await client.get(url)
        if resp.status_code != 200:
            return []

        slug_code = url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").upper()
        return self._parse_product_page(
            resp.text,
            fallback_code=card.get("title") or slug_code or fallback_code,
            categoria_slug=card.get("categoria_slug", ""),
            imagem_card=card.get("imagem_card", ""),
        )

    @staticmethod
    def _best_image_url(img_el: Any) -> str:
        """Obtém a imagem de maior resolução (removendo sufixos de thumbnail do WordPress)."""
        if not img_el:
            return ""

        srcset = (img_el.get("srcset") or "").strip()
        best_url = ""
        best_width = -1

        if srcset:
            for entry in srcset.split(","):
                parts = entry.strip().split()
                if not parts:
                    continue
                url_part = parts[0]
                width = 0
                if len(parts) >= 2 and parts[1].endswith("w"):
                    try:
                        width = int(parts[1][:-1])
                    except ValueError:
                        width = 0
                if width > best_width:
                    best_width = width
                    best_url = url_part

        if not best_url:
            best_url = (img_el.get("src") or img_el.get("data-src") or "").strip()

        if best_url:
            # Remove redimensionamento WP tipo -1024x531.jpg se quiser a original,
            # mas somente se o srcset não já trouxe a original
            return best_url
        return ""

    def _extract_images(self, soup: BeautifulSoup, imagem_card: str = "") -> List[str]:
        imagens: List[str] = []
        selectors = [
            ".elementor-widget-theme-post-featured-image img",
            ".elementor-widget-image img",
        ]
        for sel in selectors:
            for img in soup.select(sel):
                src = self._best_image_url(img)
                if not src or "wp-content/uploads/" not in src:
                    continue
                lower = src.lower()
                if any(skip in lower for skip in ("logo", "icone", "icon", "banner")):
                    continue
                if src not in imagens:
                    imagens.append(src)

        if not imagens and imagem_card:
            imagens.append(imagem_card)

        return imagens

    def _extract_categoria(
        self, soup: BeautifulSoup, categoria_slug: str = "", codigo: str = ""
    ) -> str:
        slug = categoria_slug
        if not slug:
            body = soup.find("body")
            if body:
                for cls in body.get("class", []):
                    if cls.startswith("categoria_produto-"):
                        slug = cls.replace("categoria_produto-", "", 1).strip().lower()
                        break

        if slug:
            if slug in self.CATEGORY_MAP:
                return self.CATEGORY_MAP[slug]
            return slug.replace("-", " ").upper()

        # Fallback por prefixo padrão Bortec quando o produto não possui taxonomia vinculada
        cod_up = (codigo or "").strip().upper()
        if re.match(r"^BA[\s\-]?\d+", cod_up):
            return "BARRA AXIAL"
        if re.match(r"^BI[\s\-]?\d+", cod_up):
            return "BIELETA"
        return ""

    def _extract_ficha_tecnica(self, soup: BeautifulSoup) -> Dict[str, str]:
        """Extrai todos os pares Label (h3) / Valor (p) do bloco 'Dados Técnicos'."""
        ficha: Dict[str, str] = {}
        heading = None
        for tag in soup.find_all(["h2", "h3", "h4"]):
            if "dados técnicos" in tag.get_text(" ", strip=True).lower():
                heading = tag
                break

        if not heading:
            return ficha

        # Sobe até o container flexbox pai que engloba o título e os cards de especificações
        container = heading.parent
        if container and container.parent:
            container = container.parent

        if not container:
            return ficha

        for h3 in container.find_all("h3"):
            label = h3.get_text(" ", strip=True)
            val_el = h3.find_next_sibling(["p", "div", "span"])
            if not val_el and h3.parent:
                val_el = h3.parent.find("p")
            value = val_el.get_text(" ", strip=True) if val_el else ""
            if label and value and value != "-":
                ficha[label.upper()] = value.upper()

        return ficha

    @staticmethod
    def _normalize_header(text: str) -> str:
        t = text.strip().lower()
        replacements = {
            "á": "a", "à": "a", "ã": "a", "â": "a",
            "é": "e", "ê": "e",
            "í": "i",
            "ó": "o", "õ": "o", "ô": "o",
            "ú": "u",
            "ç": "c",
        }
        for k, v in replacements.items():
            t = t.replace(k, v)
        return t

    def _extract_tables(
        self, soup: BeautifulSoup
    ) -> Tuple[List[Dict[str, str]], List[str]]:
        """
        Extrai dinamicamente as duas tabelas JetEngine da página do produto:
          - Veículos Compatíveis (Montadora, Veículo, Modelo, Ano Inicial, Ano Final, ...)
          - Referências Equivalentes (Fabricante, Código Equivalente)
        """
        aplicacoes: List[Dict[str, str]] = []
        referencias_equiv: List[str] = []

        for table in soup.select("table.jet-dynamic-table"):
            headers = [
                self._normalize_header(th.get_text(" ", strip=True))
                for th in table.select("thead th")
            ]
            rows = table.select("tbody tr")
            if not headers or not rows:
                continue

            # Tabela de Veículos Compatíveis
            if any("montadora" in h for h in headers) and any(
                "veiculo" in h for h in headers
            ):
                col_map = {h: idx for idx, h in enumerate(headers)}

                def get_cell(tds: List[Any], *candidates: str) -> str:
                    for cand in candidates:
                        for h_name, idx in col_map.items():
                            if cand in h_name and idx < len(tds):
                                return tds[idx].get_text("\n", strip=True)
                    return ""

                for tr in rows:
                    tds = tr.select("td")
                    if not tds:
                        continue
                    montadora = get_cell(tds, "montadora").replace("\n", " ").strip()
                    veiculo = get_cell(tds, "veiculo").replace("\n", " ").strip()
                    modelo = get_cell(tds, "modelo").replace("\n", " ").strip()
                    ano_ini = get_cell(tds, "ano inicial", "ano ini").replace("\n", " ").strip()
                    ano_fim = get_cell(tds, "ano final", "ano fim").replace("\n", " ").strip()
                    direcao = get_cell(tds, "sistema de direcao", "direcao").replace("\n", " ").strip()
                    lado = get_cell(tds, "lado de montagem", "lado").replace("\n", " ").strip()
                    obs = get_cell(tds, "observacoes", "observacao").replace("\n", " ").strip()
                    codigos_orig = get_cell(tds, "codigos originais", "original")

                    if not montadora and not veiculo:
                        continue

                    aplicacoes.append(
                        {
                            "montadora": montadora,
                            "veiculo": veiculo,
                            "modelo": modelo,
                            "ano_inicio": ano_ini,
                            "ano_fim": ano_fim,
                            "direcao": direcao,
                            "lado": lado,
                            "observacao": obs,
                            "codigos_originais": codigos_orig,
                        }
                    )

            # Tabela de Referências Equivalentes
            elif any("fabricante" in h for h in headers) and any(
                "equivalente" in h or "codigo" in h for h in headers
            ):
                idx_fab = next(
                    (i for i, h in enumerate(headers) if "fabricante" in h), 0
                )
                idx_cod = next(
                    (
                        i
                        for i, h in enumerate(headers)
                        if "equivalente" in h or "codigo" in h
                    ),
                    1,
                )
                for tr in rows:
                    tds = tr.select("td")
                    if len(tds) <= max(idx_fab, idx_cod):
                        continue
                    fab = tds[idx_fab].get_text(" ", strip=True).upper()
                    cod = tds[idx_cod].get_text(" ", strip=True).upper()
                    if not fab or not cod:
                        continue
                    # Evita repetir a própria marca Bortec nas referências cruzadas
                    if fab == "BORTEC":
                        continue
                    ref = f"{fab}: {cod}"
                    if ref not in referencias_equiv:
                        referencias_equiv.append(ref)

        return aplicacoes, referencias_equiv

    @staticmethod
    def _parse_original_codes(raw_oem: str, montadora: str) -> List[str]:
        """Converte a célula 'Códigos Originais' (que pode conter quebras de linha) em lista 'MARCA: CODIGO'."""
        if not raw_oem:
            return []

        montadora_up = (montadora or "").strip().upper()
        refs: List[str] = []
        # Quebra por linha, ponto-e-vírgula, barra ou vírgula
        parts = re.split(r"[\r\n;,/]+", raw_oem)
        for part in parts:
            code = re.sub(r"\s+", " ", part).strip().upper()
            if not code:
                continue

            # Se já vier prefixado com a montadora (ex: "TOYOTA 45510-02220")
            if montadora_up and code.startswith(f"{montadora_up} "):
                code_only = code[len(montadora_up) :].strip(" :-")
                ref = f"{montadora_up}: {code_only}" if code_only else code
            elif ":" in code:
                ref = code
            elif montadora_up:
                ref = f"{montadora_up}: {code}"
            else:
                ref = f"OEM: {code}"

            if ref not in refs:
                refs.append(ref)

        return refs

    def _parse_product_page(
        self,
        html: str,
        fallback_code: str,
        categoria_slug: str = "",
        imagem_card: str = "",
    ) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")

        h1 = soup.select_one("h1")
        codigo_final = (
            h1.get_text(" ", strip=True) if h1 else fallback_code
        ).strip().upper()

        descricao_produto = self._extract_categoria(
            soup, categoria_slug=categoria_slug, codigo=codigo_final
        )
        imagens = self._extract_images(soup, imagem_card=imagem_card)
        imagem_principal = imagens[0] if imagens else ""
        ficha_tecnica = self._extract_ficha_tecnica(soup)
        aplicacoes, referencias_equiv = self._extract_tables(soup)

        # Coleta todos os códigos originais globais do produto para o caso sem aplicações
        oems_globais: List[str] = []
        for app in aplicacoes:
            for ref in self._parse_original_codes(
                app.get("codigos_originais", ""), app.get("montadora", "")
            ):
                if ref not in oems_globais:
                    oems_globais.append(ref)

        resultados: List[Dict[str, Any]] = []

        if aplicacoes:
            for app in aplicacoes:
                oems_linha = self._parse_original_codes(
                    app.get("codigos_originais", ""), app.get("montadora", "")
                )
                # Prioriza OEMs da própria linha + demais OEMs + referências equivalentes
                refs_completas: List[str] = []
                for r in oems_linha + oems_globais + referencias_equiv:
                    if r not in refs_completas:
                        refs_completas.append(r)

                raw_item = {
                    "marca_peca": "BORTEC",
                    "provedor": self.config.get("nome", "BORTEC"),
                    "codigo": codigo_final,
                    "descricao_produto": descricao_produto,
                    "montadora": app["montadora"],
                    "modelo": app["veiculo"],
                    "versao": app["modelo"],
                    "ano_inicio": app["ano_inicio"],
                    "ano_fim": app["ano_fim"],
                    "direcao": app["direcao"],
                    "lado": app["lado"],
                    "observacao": app["observacao"],
                    "imagem": imagem_principal,
                    "imagens": imagens,
                    "referencias": refs_completas,
                    "ficha_tecnica": ficha_tecnica,
                }
                resultados.append(self.formatar_resultado(raw_item))
        else:
            # Produto encontrado sem tabela de aplicações
            raw_item = {
                "marca_peca": "BORTEC",
                "provedor": self.config.get("nome", "BORTEC"),
                "codigo": codigo_final,
                "descricao_produto": descricao_produto,
                "montadora": "",
                "modelo": "",
                "versao": "",
                "ano_inicio": "",
                "ano_fim": "",
                "direcao": "",
                "lado": "",
                "observacao": "",
                "imagem": imagem_principal,
                "imagens": imagens,
                "referencias": referencias_equiv,
                "ficha_tecnica": ficha_tecnica,
            }
            resultados.append(self.formatar_resultado(raw_item, skip_automaker=True))

        return resultados
