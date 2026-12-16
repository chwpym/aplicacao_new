import asyncio
import json
import os
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.providers.base_provider import BaseProvider
from app.services.logging_service import logger


class HeliarProvider(BaseProvider):
    """
    Provedor nativo para o catálogo oficial de baterias Heliar (Clarios).

    Arquitetura Híbrida (JSON Remoto no GitHub + Fallback Local + Cache em Memória):
      - Se `config["url"]` apontar para um JSON remoto (ex: GitHub Raw), baixa e mantém
        em cache na memória com TTL de 1 hora (protegido por asyncio.Lock).
      - Em caso de indisponibilidade remota ou se não houver URL JSON configurada,
        carrega instantaneamente o arquivo local `backend/app/data/heliar_catalog.json`
        com detecção automática de atualização por `mtime`.
      - Busca por código Heliar (ex: HE50GD, H60DD, HAGM60HD, HEFB68HD) com suporte
        a variações com/sem hífen e espaços, retornando ficha técnica completa, imagem HD
        e todas as aplicações veiculares agrupadas por faixa de ano.
    """

    CACHE_TTL_SECONDS = 3600  # 1 hora
    REMOTE_RETRY_COOLDOWN_SECONDS = 600  # 10 min de cooldown se URL remota falhar/404
    MAX_PARTIAL_PRODUCTS = 3
    MAX_VEHICLE_RESULTS = 150

    MAKE_ALIASES = {
        "VW": "VOLKSWAGEN",
        "VOLKS": "VOLKSWAGEN",
        "GM": "CHEVROLET",
        "CHEV": "CHEVROLET",
        "MB": "MERCEDES",
        "MERCEDESBENZ": "MERCEDES",
        "CITROEN": "CITROEN",
    }

    _BASE_DIR = os.path.dirname(os.path.abspath(__file__))  # backend/app/providers
    _APP_DIR = os.path.dirname(_BASE_DIR)  # backend/app
    LOCAL_CATALOG_PATH = os.path.join(_APP_DIR, "data", "heliar_catalog.json")

    # Cache compartilhado em memória
    _catalog_cache: Optional[Dict[str, Any]] = None
    _catalog_source: str = ""
    _catalog_ts: float = 0.0
    _remote_fail_ts: float = 0.0
    _local_mtime: float = 0.0
    _lock: Optional[asyncio.Lock] = None

    def __init__(self, config: Dict[str, Any]):
        if not config.get("nome"):
            config["nome"] = "HELIAR"
        self.config = config
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
        }

    @classmethod
    def _get_lock(cls) -> asyncio.Lock:
        if cls._lock is None:
            cls._lock = asyncio.Lock()
        return cls._lock

    @staticmethod
    def _clean_code(value: str) -> str:
        return re.sub(r"[^A-Z0-9]", "", (value or "").upper())

    @staticmethod
    def _normalize_text(value: str) -> str:
        """Remove acentos, converte para maiúsculas e normaliza espaços."""
        if not value:
            return ""
        nfkd = unicodedata.normalize("NFKD", str(value))
        no_accents = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
        return re.sub(r"\s+", " ", no_accents).strip().upper()

    def _get_remote_json_url(self) -> Optional[str]:
        url = (self.config.get("url") or "").strip()
        if url.startswith(("http://", "https://")) and ".json" in url.lower():
            return url
        return None

    def _load_local_catalog(self) -> Optional[Dict[str, Any]]:
        if not os.path.exists(self.LOCAL_CATALOG_PATH):
            return None
        try:
            mtime = os.path.getmtime(self.LOCAL_CATALOG_PATH)
            if (
                self.__class__._catalog_cache is not None
                and self.__class__._catalog_source == "local"
                and self.__class__._local_mtime == mtime
            ):
                return self.__class__._catalog_cache

            with open(self.LOCAL_CATALOG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)

            if isinstance(data, dict) and isinstance(data.get("products"), dict):
                self.__class__._catalog_cache = data
                self.__class__._catalog_source = "local"
                self.__class__._catalog_ts = time.monotonic()
                self.__class__._local_mtime = mtime
                return data
        except Exception as exc:
            logger.warning("HELIAR", f"Erro ao carregar catálogo local: {exc}")
        return None

    async def _load_catalog(self) -> Optional[Dict[str, Any]]:
        remote_url = self._get_remote_json_url()
        now = time.monotonic()

        # Se já há cache remoto válido dentro do TTL, retorna imediato
        if (
            remote_url
            and self.__class__._catalog_cache is not None
            and self.__class__._catalog_source == remote_url
            and (now - self.__class__._catalog_ts) < self.CACHE_TTL_SECONDS
        ):
            return self.__class__._catalog_cache

        # Se a URL remota falhou recentemente (ex: 404 antes do push na main), respeita cooldown e usa local
        if (
            remote_url
            and self.__class__._remote_fail_ts > 0
            and (now - self.__class__._remote_fail_ts) < self.REMOTE_RETRY_COOLDOWN_SECONDS
        ):
            return self._load_local_catalog()

        # Sem URL remota JSON configurada -> usa arquivo local com check de mtime
        if not remote_url:
            return self._load_local_catalog()

        async with self._get_lock():
            now = time.monotonic()
            if (
                self.__class__._catalog_cache is not None
                and self.__class__._catalog_source == remote_url
                and (now - self.__class__._catalog_ts) < self.CACHE_TTL_SECONDS
            ):
                return self.__class__._catalog_cache

            try:
                async with httpx.AsyncClient(
                    headers=self.headers, timeout=10.0, follow_redirects=True
                ) as client:
                    resp = await client.get(remote_url)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, dict) and isinstance(data.get("products"), dict):
                            self.__class__._catalog_cache = data
                            self.__class__._catalog_source = remote_url
                            self.__class__._catalog_ts = time.monotonic()
                            logger.info(
                                "HELIAR",
                                f"Catálogo remoto carregado ({len(data['products'])} SKUs) de {remote_url}",
                            )
                            return data
            except Exception as exc:
                logger.warning(
                    "HELIAR",
                    f"Falha ao baixar catálogo remoto ({remote_url}): {exc}. Usando fallback local.",
                )

            # Marca cooldown para não retentar a URL remota a cada busca
            self.__class__._remote_fail_ts = time.monotonic()

            # Fallback seguro: mantém cache anterior ou lê arquivo local
            if self.__class__._catalog_cache is not None:
                return self.__class__._catalog_cache
            return self._load_local_catalog()

    @staticmethod
    def _build_ficha_tecnica(specs: Dict[str, Any]) -> Dict[str, str]:
        ficha: Dict[str, str] = {}
        if not isinstance(specs, dict):
            return ficha

        c20 = str(specs.get("C20") or "").strip()
        c10 = str(specs.get("C10") or "").strip()
        cca = str(specs.get("CCA") or "").strip()
        comp = str(specs.get("Comprimento") or "").strip()
        larg = str(specs.get("Largura") or "").strip()
        alt = str(specs.get("Altura") or "").strip()
        garantia = str(specs.get("Garantia") or "").strip()
        polaridade = str(specs.get("Polaridade") or "").strip()
        rc = str(specs.get("RC") or "").strip()

        if c20:
            ficha["CAPACIDADE (C20)"] = f"{c20} AH" if "AH" not in c20.upper() else c20.upper()
        if c10:
            ficha["CAPACIDADE (C10)"] = f"{c10} AH" if "AH" not in c10.upper() else c10.upper()
        if cca:
            ficha["CCA"] = f"{cca} A" if not cca.upper().endswith("A") else cca.upper()
        if comp and larg and alt:
            ficha["DIMENSÕES (C X L X A)"] = f"{comp} X {larg} X {alt} MM"
        if comp:
            ficha["COMPRIMENTO"] = f"{comp} MM" if "MM" not in comp.upper() else comp.upper()
        if larg:
            ficha["LARGURA"] = f"{larg} MM" if "MM" not in larg.upper() else larg.upper()
        if alt:
            ficha["ALTURA"] = f"{alt} MM" if "MM" not in alt.upper() else alt.upper()
        if garantia:
            ficha["GARANTIA"] = garantia.upper()
        if polaridade:
            ficha["POLARIDADE"] = polaridade.upper()
        if rc:
            ficha["RESERVA DE CAPACIDADE"] = rc.upper()

        return ficha

    @staticmethod
    def _build_descricao(sku: str, title: str, specs: Dict[str, Any]) -> str:
        t = (title or "").strip()
        if t:
            # Remove o código duplicado do início se houver (ex: "H65HD: 65Ah - Baterias Automotivas...")
            cleaned = re.sub(rf"^{re.escape(sku)}\s*[:\-–]?\s*", "", t, flags=re.I).strip(" :-–")
            if cleaned:
                return f"BATERIA HELIAR {cleaned}".upper() if "BATERIA" not in cleaned.upper() else cleaned.upper()
        c20 = str(specs.get("C20") or specs.get("C10") or "").strip()
        if c20:
            return f"BATERIA HELIAR {c20}AH".upper()
        return f"BATERIA HELIAR {sku}".upper()

    def _find_matching_products(
        self, products: Dict[str, Dict[str, Any]], termo: str
    ) -> List[Dict[str, Any]]:
        raw = (termo or "").strip()
        clean_term = self._clean_code(raw)
        if not clean_term:
            return []

        # 1. Match exato por SKU (aceita "HE60HD", "HE-60HD", "HE 60HD")
        for sku, prod in products.items():
            if self._clean_code(sku) == clean_term:
                return [prod]

        # Se o termo tiver múltiplas palavras (ex: "GOL 2020", "VW ONIX"),
        # não força match parcial de SKU — deixa seguir para busca por veículo.
        if len(raw.split()) > 1:
            return []

        # 2. Match por prefixo de SKU (ex: "HE50" -> "HE50GD")
        if len(clean_term) >= 3:
            prefix_matches = [
                prod
                for sku, prod in products.items()
                if self._clean_code(sku).startswith(clean_term)
            ]
            if prefix_matches:
                return prefix_matches[: self.MAX_PARTIAL_PRODUCTS]

        # 3. Match por substring no SKU (ex: "60HD" -> "HE60HD", "HAGM60HD")
        if len(clean_term) >= 4:
            sub_matches = [
                prod
                for sku, prod in products.items()
                if clean_term in self._clean_code(sku)
            ]
            if sub_matches:
                return sub_matches[: self.MAX_PARTIAL_PRODUCTS]

        return []

    def _find_matching_by_vehicle(
        self, products: Dict[str, Dict[str, Any]], termo: str
    ) -> List[Tuple[int, Dict[str, Any], Dict[str, Any]]]:
        """
        Busca reversa por nome do veículo, montadora e/ou ano (ex: "ONIX 2020",
        "VW GOL 2018", "COROLLA", "CG 160").
        Retorna lista de (score, product_dict, app_dict) ordenada por relevância.
        """
        norm = self._normalize_text(termo)
        raw_tokens = [t for t in re.split(r"[\s/\-,]+", norm) if t]
        if not raw_tokens:
            return []

        year_filter: Optional[int] = None
        text_tokens: List[str] = []
        for tok in raw_tokens:
            if re.fullmatch(r"(19\d{2}|20\d{2})", tok):
                year_filter = int(tok)
            else:
                mapped = self.MAKE_ALIASES.get(tok, tok)
                text_tokens.append(mapped)

        if not text_tokens:
            return []

        hits: List[Tuple[int, Dict[str, Any], Dict[str, Any]]] = []

        for prod in products.values():
            for app in (prod.get("applications") or []):
                y_start = app.get("year_start") or 0
                y_end = app.get("year_end") or 9999
                if year_filter is not None and not (y_start <= year_filter <= y_end):
                    continue

                make_norm = self._normalize_text(app.get("make") or "")
                model_norm = self._normalize_text(app.get("model") or "")
                type_norm = self._normalize_text(app.get("type") or "")
                haystack = f"{make_norm} {model_norm} {type_norm}"
                haystack_compact = re.sub(r"[^A-Z0-9]", "", haystack)
                haystack_words = set(re.split(r"[^A-Z0-9]+", haystack))

                matched_all = True
                all_exact_words = True
                score = 0
                for tok in text_tokens:
                    if tok in haystack_words:
                        score += 10
                    elif len(tok) >= 4 and (tok in haystack or tok in haystack_compact):
                        score += 5
                        all_exact_words = False
                    else:
                        matched_all = False
                        break

                if not matched_all:
                    continue

                if all_exact_words:
                    score += 50
                # Bônus se o nome do modelo começar com o primeiro token buscado
                if model_norm.startswith(text_tokens[0]):
                    score += 8
                # Desempate por anos mais recentes
                score_key = (1 if all_exact_words else 0, score, int(y_end), prod.get("sku") or "")
                hits.append((score_key, prod, app))

        # Se houver resultados com todas as palavras exatas (ex: "GOL" != "GOLF"), descarta substrings parciais
        exact_hits = [h for h in hits if h[0][0] == 1]
        if exact_hits:
            hits = exact_hits

        hits.sort(key=lambda item: item[0], reverse=True)
        return hits[: self.MAX_VEHICLE_RESULTS]

    def _format_product_app(
        self,
        prod: Dict[str, Any],
        app: Optional[Dict[str, Any]],
        provider_name: str,
        ficha: Dict[str, str],
        descricao: str,
    ) -> Dict[str, Any]:
        sku = (prod.get("sku") or "").strip().upper()
        image = (prod.get("image") or "").strip()
        imagens = [image] if image else []

        if app is not None:
            vtype = (app.get("type") or "").strip()
            make = (app.get("make") or "").strip()
            model = (app.get("model") or "").strip()
            y_start = app.get("year_start")
            y_end = app.get("year_end")
            ano_ini = str(y_start) if y_start else ""
            ano_fim = str(y_end) if y_end else ""
            obs = "" if vtype.lower() == "carro" else vtype.upper()
        else:
            make = model = ano_ini = ano_fim = obs = ""

        raw_item = {
            "marca_peca": "HELIAR",
            "provedor": provider_name,
            "codigo": sku,
            "descricao_produto": descricao,
            "montadora": make,
            "modelo": model,
            "versao": "",
            "ano_inicio": ano_ini,
            "ano_fim": ano_fim,
            "observacao": obs,
            "imagem": image,
            "imagens": imagens,
            "ficha_tecnica": ficha,
        }
        return self.formatar_resultado(raw_item)

    async def buscar(self, termo: str) -> List[Dict[str, Any]]:
        if not termo or not str(termo).strip():
            return []

        catalog = await self._load_catalog()
        if not catalog:
            logger.warning("HELIAR", "Catálogo Heliar não encontrado (nem remoto nem local).")
            return []

        products = catalog.get("products") or {}
        termo_str = str(termo).strip()
        provider_name = self.config.get("nome", "HELIAR")
        resultados: List[Dict[str, Any]] = []

        # 1. Tenta busca por código da bateria Heliar (ex: HE60HD, HE-50GD, HAGM60HD)
        matched_products = self._find_matching_products(products, termo_str)
        if matched_products:
            for prod in matched_products:
                sku = (prod.get("sku") or "").strip().upper()
                specs = prod.get("specs") or {}
                ficha = self._build_ficha_tecnica(specs)
                descricao = self._build_descricao(sku, prod.get("title") or "", specs)
                apps = prod.get("applications") or []
                if apps:
                    for app in apps:
                        resultados.append(
                            self._format_product_app(prod, app, provider_name, ficha, descricao)
                        )
                else:
                    resultados.append(
                        self._format_product_app(prod, None, provider_name, ficha, descricao)
                    )
            return resultados

        # 2. Fallback inteligente: busca por nome do veículo / montadora / ano (ex: "ONIX 2020", "VW GOL")
        vehicle_hits = self._find_matching_by_vehicle(products, termo_str)
        if not vehicle_hits:
            return []

        # Cache local de ficha/descrição por SKU para não recalcular em cada linha
        meta_cache: Dict[str, Tuple[Dict[str, str], str]] = {}
        for _, prod, app in vehicle_hits:
            sku = (prod.get("sku") or "").strip().upper()
            if sku not in meta_cache:
                specs = prod.get("specs") or {}
                meta_cache[sku] = (
                    self._build_ficha_tecnica(specs),
                    self._build_descricao(sku, prod.get("title") or "", specs),
                )
            ficha, descricao = meta_cache[sku]
            resultados.append(
                self._format_product_app(prod, app, provider_name, ficha, descricao)
            )

        return resultados
