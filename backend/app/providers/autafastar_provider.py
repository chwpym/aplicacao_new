import httpx
import re
import asyncio
from typing import List, Dict, Any, Tuple
from bs4 import BeautifulSoup
from app.providers.base_provider import BaseProvider
from app.services.logging_service import logger


class AutafastarProvider(BaseProvider):
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.last_error = None
        self.base_url = "https://www.autafastar.com.br"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": "https://www.autafastar.com.br/",
        }

    async def buscar(self, termo: str) -> List[Dict[str, Any]]:
        """
        Realiza a busca no catálogo Autafastar.
        """
        self.last_error = None
        search_url = f"{self.base_url}/busca/{termo}/"

        async with httpx.AsyncClient(
            timeout=30.0, verify=False, follow_redirects=True
        ) as client:
            try:
                response = await client.get(search_url, headers=self.headers)
                if response.status_code != 200:
                    logger.error(
                        "AUTAFASTAR", f"Erro na busca: Status {response.status_code}"
                    )
                    self.last_error = {
                        "code": "server_error"
                        if response.status_code >= 500
                        else "provider_error",
                        "message": f"Catálogo Autafastar retornou HTTP {response.status_code}.",
                    }
                    return []

                return await self._parse_search_results(response.text, client)
            except httpx.TimeoutException:
                logger.error("AUTAFASTAR", f"Timeout ao buscar {termo}")
                self.last_error = {
                    "code": "timeout",
                    "message": "Tempo limite esgotado (timeout) ao consultar o catálogo Autafastar.",
                }
                return []
            except httpx.RequestError as e:
                logger.error("AUTAFASTAR", f"Erro de conexão ao buscar {termo}: {e}")
                self.last_error = {
                    "code": "network_error",
                    "message": "Não foi possível conectar ao site da Autafastar (fora do ar ou bloqueado).",
                }
                return []
            except Exception as e:
                logger.error("AUTAFASTAR", f"Erro ao buscar: {str(e)}")
                self.last_error = {
                    "code": "provider_error",
                    "message": f"Erro ao processar resposta do catálogo Autafastar: {e}",
                }
                return []

    async def _parse_search_results(
        self, html: str, client: httpx.AsyncClient
    ) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        product_wrappers = soup.select(".wrapper-produto")

        if not product_wrappers:
            return []

        tasks = []
        seen_skus = set()

        for wrapper in product_wrappers:
            link_elem = wrapper.select_one("a[href]")
            if not link_elem:
                continue

            product_url = link_elem["href"]
            if not product_url.startswith("http"):
                product_url = f"{self.base_url}{product_url}"

            sku_elem = wrapper.select_one(".codigo")
            sku = sku_elem.get_text(strip=True).upper() if sku_elem else ""

            # O site Autafastar repete um card por aplicação para o mesmo SKU,
            # mas a página de detalhe já lista todas as aplicações em #compativeis.
            # Deduplicar por SKU evita requisições redundantes, rate-limit e linhas lixo.
            dedup_key = sku or product_url
            if dedup_key in seen_skus:
                continue
            seen_skus.add(dedup_key)

            aplicacao_elem = wrapper.select_one(".aplicacao")
            aplicacao_text = (
                aplicacao_elem.get_text(strip=True) if aplicacao_elem else ""
            )

            img_elem = wrapper.select_one("img.thumbnail-produto")
            img_url = ""
            if img_elem:
                img_url = img_elem.get("src", "")
                if img_url and not img_url.startswith("http"):
                    img_url = f"{self.base_url}{img_url}"

            # Extração dinâmica da marca (Autafastar vs Shockbras)
            fornecedor_img = wrapper.select_one(".fornecedor img")
            marca_peca = "AUTAFASTAR"
            if fornecedor_img:
                logo_src = fornecedor_img.get("src", "").lower()
                if "shockbras" in logo_src:
                    marca_peca = "SHOCKBRAS"
                elif "autafastar" in logo_src:
                    marca_peca = "AUTAFASTAR"

            tasks.append(
                self._get_product_details(
                    client, product_url, sku, aplicacao_text, img_url, marca_peca
                )
            )

        results = await asyncio.gather(*tasks)

        flattened_results = []
        for sublist in results:
            flattened_results.extend(sublist)

        return flattened_results

    # ─────────────────────────────────────────────────────────────
    # PARSERS DE LIMPEZA E EXTRAÇÃO ESTRUTURADA
    # ─────────────────────────────────────────────────────────────

    def _extrair_anos_autafastar(self, texto: str) -> Tuple[str, str, str]:
        """
        Extrai ano inicial e final de 4 dígitos (19xx/20xx) e retorna
        (ano_ini, ano_fim, texto_sem_anos), sem confundir modelos numéricos
        como 205, 306, 307 com anos.
        """
        t = texto
        ano_ini = ""
        ano_fim = ""

        # 1. Intervalo completo: 1983/1998 ou 1983-1998
        m = re.search(
            r"(?<!\d)((?:19|20)\d{2})\s*[/\-–]\s*((?:19|20)\d{2})(?!\d)", t
        )
        if m:
            ano_ini, ano_fim = m.group(1), m.group(2)
            t = t[: m.start()] + " " + t[m.end() :]
        else:
            # 2. Intervalo aberto: 1999/... ou 2004/.. ou 2004--> ou 2004 em diante
            m = re.search(
                r"(?<!\d)((?:19|20)\d{2})\s*(?:/\s*\.{2,3}|\.{2,3}|-->|/-->|\+|EM\s+DIANTE)",
                t,
                re.IGNORECASE,
            )
            if m:
                ano_ini, ano_fim = m.group(1), ""
                t = t[: m.start()] + " " + t[m.end() :]
            else:
                # 3. Ano único de 4 dígitos
                m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", t)
                if m:
                    ano_ini, ano_fim = m.group(1), ""
                    t = t[: m.start()] + " " + t[m.end() :]

        # Limpa resíduos como "/...", "..." ou "/" soltos
        t = re.sub(r"\s*/\s*\.{2,3}\s*", " ", t)
        t = re.sub(r"\s*\.{2,3}\s*", " ", t)
        t = re.sub(r"\s+", " ", t).strip()
        return ano_ini, ano_fim, t

    def _extrair_lado_posicao(self, texto: str) -> Tuple[str, str, str]:
        """
        Extrai lado (LD/LE, LD, LE, DIR, ESQ) e posição (DIANTEIRO, TRASEIRO)
        e retorna (lado, posicao, texto_limpo).
        """
        t = texto
        lado = ""
        posicao = ""

        # Lado: LD/LE, LE/LD, LD, LE, ESQ/DIR, DIR/ESQ
        m_lado = re.search(
            r"\b(LD\s*/\s*LE|LE\s*/\s*LD|DIR\s*/\s*ESQ|ESQ\s*/\s*DIR|LD|LE|DIREITO|ESQUERDO)\b",
            t,
            re.IGNORECASE,
        )
        if m_lado:
            lado = re.sub(r"\s+", "", m_lado.group(1).upper())
            t = t[: m_lado.start()] + " " + t[m_lado.end() :]

        # Posição: DIANTEIRO / TRASEIRO
        m_pos = re.search(
            r"\b(DIANTEIR[OA]|TRASEIR[OA]|DIANT\.?|TRAS\.?)\b",
            t,
            re.IGNORECASE,
        )
        if m_pos:
            pos_raw = m_pos.group(1).upper().rstrip(".")
            if pos_raw.startswith("DIANT"):
                posicao = "DIANTEIRO"
            elif pos_raw.startswith("TRAS"):
                posicao = "TRASEIRO"
            t = t[: m_pos.start()] + " " + t[m_pos.end() :]

        t = re.sub(r"\s+", " ", t).strip()
        return lado, posicao, t

    def _extrair_restricao(self, texto: str) -> Tuple[str, str]:
        """
        Extrai restrições como '(APÓS CHASSI 11311)' ou 'APÓS CHASSIS 10311'
        para o campo restricao, mantendo o nome do veículo limpo.
        """
        t = texto
        restricoes = []

        # 1. Parênteses contendo informações de chassi/restrição
        for m in list(re.finditer(r"\(([^)]+)\)", t)):
            conteudo = m.group(1).strip()
            if re.search(
                r"(CHASSI|AP[OÓ]S|AT[EÉ]|C/|S/|EXCETO|SOMENTE|APENAS|DIR\.?|HIDR|MEC)",
                conteudo,
                re.IGNORECASE,
            ):
                restricoes.append(conteudo)
                t = t.replace(m.group(0), " ")

        # 2. Expressões soltas de chassi fora de parênteses (ex: APÓS CHASSIS 10311)
        m_chassi = re.search(
            r"\b((?:AP[OÓ]S|AT[EÉ])\s+CHASSI[S]?\s*[A-Z0-9\-/\.]+)",
            t,
            re.IGNORECASE,
        )
        if m_chassi:
            restricoes.append(m_chassi.group(1).strip())
            t = t[: m_chassi.start()] + " " + t[m_chassi.end() :]

        t = re.sub(r"\s+", " ", t).strip(" -/,")
        return " | ".join(restricoes), t

    def _parse_compativel(self, comp: str) -> List[Dict[str, Any]]:
        """
        Converte uma linha de '#compativeis' em 1 ou mais dicionários limpos
        (separando múltiplos modelos por vírgula, como 'XSARA, XSARA BREAK').
        A montadora é deduzida centralmente pelo AutomakerService via BaseProvider.
        """
        ano_ini, ano_fim, resto = self._extrair_anos_autafastar(comp)
        lado, posicao, resto = self._extrair_lado_posicao(resto)
        restricao, resto = self._extrair_restricao(resto)

        # Extrair motorização (Ex: 1.6 16V, 1.0 8V / 16V, 1.0, 2.0 TURBO)
        motor = ""
        motor_match = re.search(
            r"\b(\d\.\d(?:\s*\d+V(?:\s*/\s*\d+V)?)?(?:\s+(?:TURBO|FLEX|DIESEL|TD|TDI|TSI|MPFI|EFI|GASOLINA))?)\b",
            resto,
            re.IGNORECASE,
        )
        if motor_match:
            motor = re.sub(r"\s*/\s*", "/", motor_match.group(1).strip())
            resto = (
                resto[: motor_match.start()] + " " + resto[motor_match.end() :]
            ).strip()

        resto = re.sub(r"\s+", " ", resto).strip(" -/,")

        # Separa múltiplos modelos listados na mesma linha (ex: "XSARA, XSARA BREAK")
        modelos = [m.strip(" -/") for m in resto.split(",") if m.strip(" -/")]
        if not modelos:
            return []

        parsed = []
        for modelo_limpo in modelos:
            parsed.append(
                {
                    # Deixa montadora vazia para o AutomakerService central (BaseProvider) deduzir pelo modelo
                    "montadora": "",
                    "modelo": modelo_limpo,
                    "motor": motor,
                    "lado": lado,
                    "posicao": posicao,
                    "restricao": restricao,
                    "ano_inicio": ano_ini,
                    "ano_fim": ano_fim,
                }
            )
        return parsed

    async def _get_product_details(
        self,
        client: httpx.AsyncClient,
        url: str,
        sku: str,
        aplicacao_base: str,
        img_url: str,
        marca_peca: str,
    ) -> List[Dict[str, Any]]:
        """
        Navega até a página do produto para extrair informações completas.
        """
        try:
            response = await client.get(url, headers=self.headers)
            if response.status_code != 200:
                return []

            soup = BeautifulSoup(response.text, "html.parser")

            # 0. Imagens da Galeria
            imagens = []
            img_elements = soup.select(
                ".produto-imagem img, .galeria img, [data-fancybox] img, #galeria img, .slick-slide img, .thumbs img"
            )
            for img in img_elements:
                src = img.get("src", "")
                if src:
                    if not src.startswith("http"):
                        src = f"{self.base_url}{src}"
                    if (
                        "produto" in src.lower()
                        and "logo" not in src.lower()
                        and src not in imagens
                    ):
                        imagens.append(src)

            if not imagens and img_url:
                imagens = [img_url]

            # 1. Referências Cruzadas (Similares)
            referencias = []
            similares_container = soup.select_one("#similares")
            if similares_container:
                ref_items = similares_container.select("p")
                for item in ref_items:
                    text = item.get_text(strip=True).strip()
                    if text.startswith("-"):
                        text = text[1:].strip()
                    if text:
                        referencias.append(text.upper())

            # 2. Especificações (Ficha Técnica)
            ficha_tecnica = {}
            especs_container = soup.select_one("#especificacoes")
            if especs_container:
                spec_items = especs_container.select("p")
                for item in spec_items:
                    text = item.get_text(strip=True)
                    if text.startswith("-"):
                        text = text[1:].strip()

                    if ":" in text:
                        k, v = text.split(":", 1)
                        ficha_tecnica[k.strip().upper()] = v.strip().upper()
                    elif text:
                        ficha_tecnica[text.upper()] = "-"

            # 3. Compatíveis (Aplicações Detalhadas)
            items = []
            compativeis_container = soup.select_one("#compativeis")
            compativeis_list = []
            if compativeis_container:
                comp_items = compativeis_container.select("p")
                for item in comp_items:
                    c_text = item.get_text(strip=True)
                    if c_text.startswith("-"):
                        c_text = c_text[1:].strip()
                    if c_text:
                        compativeis_list.append(c_text)

            if not compativeis_list and aplicacao_base:
                compativeis_list = [aplicacao_base]

            for comp in compativeis_list:
                parsed_entries = self._parse_compativel(comp)
                for entry in parsed_entries:
                    res = {
                        "marca_peca": marca_peca,
                        "codigo": sku,
                        "montadora": entry["montadora"],
                        "modelo": entry["modelo"],
                        "motor": entry["motor"],
                        "lado": entry["lado"],
                        "posicao": entry["posicao"],
                        "restricao": entry["restricao"],
                        "ano_inicio": entry["ano_inicio"],
                        "ano_fim": entry["ano_fim"],
                        "imagem": imagens[0] if imagens else img_url,
                        "imagens": imagens,
                        "referencias": referencias,
                        "ficha_tecnica": ficha_tecnica,
                        "observacao": "",
                    }
                    items.append(self.formatar_resultado(res))

            return items

        except Exception as e:
            logger.error("AUTAFASTAR", f"Erro no hydration ({sku}): {str(e)}")
            return []
