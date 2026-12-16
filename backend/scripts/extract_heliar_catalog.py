"""
Extrator incremental de alta performance do catálogo oficial Heliar (Clarios.Fitment).

Varre a API pública da Heliar (/api/fitment/* + /api/products/find) para todos
os tipos de veículos (Carro, Moto, Frota, Agrícola), salva progresso em formato
JSONL append-only (O(1) de I/O, retomável sem perda de progresso), inverte o índice
para SKU -> ficha técnica + imagem HD + aplicações agrupadas por faixa de ano,
enriquece com dados extras da página de detalhes (Garantia, etc.) e salva
o resultado final em backend/app/data/heliar_catalog.json.

Uso:
    python backend/scripts/extract_heliar_catalog.py
    python backend/scripts/extract_heliar_catalog.py --concurrency 30
    python backend/scripts/extract_heliar_catalog.py --build-only
"""

import argparse
import asyncio
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup

BASE_URL = "https://www.heliar.com"
CULTURE = "pt-br"
MIN_YEAR = 1950
MAX_YEAR = 2030

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.dirname(SCRIPT_DIR)
OUTPUT_PATH = os.path.join(BACKEND_DIR, "app", "data", "heliar_catalog.json")

LEGACY_CHECKPOINT_PATH = os.path.join(SCRIPT_DIR, ".heliar_extract_checkpoint.json")
COMBOS_CACHE_PATH = os.path.join(SCRIPT_DIR, ".heliar_combos.json")
RESULTS_JSONL_PATH = os.path.join(SCRIPT_DIR, ".heliar_results.jsonl")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}


async def fetch_json(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    path: str,
    params: Dict[str, Any],
    retries: int = 4,
) -> Optional[Any]:
    url = f"{BASE_URL}{path}"
    for attempt in range(1, retries + 1):
        try:
            async with sem:
                resp = await client.get(url, params=params)
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 404:
                return []
            if resp.status_code in (429, 500, 502, 503, 504):
                await asyncio.sleep(0.5 * (2 ** (attempt - 1)))
                continue
            return []
        except Exception:
            if attempt < retries:
                await asyncio.sleep(0.6 * (2 ** (attempt - 1)))
            else:
                return None
    return None


def group_years(years: List[int]) -> List[Tuple[int, int]]:
    """Agrupa lista de anos em intervalos contíguos [(inicio, fim), ...]."""
    uniq = sorted(set(years))
    if not uniq:
        return []
    ranges: List[Tuple[int, int]] = []
    start = prev = uniq[0]
    for y in uniq[1:]:
        if y == prev + 1:
            prev = y
        else:
            ranges.append((start, prev))
            start = prev = y
    ranges.append((start, prev))
    return ranges


def normalize_sku(sku: str) -> str:
    return re.sub(r"\s+", "", (sku or "").strip().upper())


def migrate_legacy_checkpoint() -> None:
    """Migra checkpoint antigo (.json único) para combos.json + results.jsonl."""
    if not os.path.exists(LEGACY_CHECKPOINT_PATH):
        return
    if os.path.exists(COMBOS_CACHE_PATH) and os.path.exists(RESULTS_JSONL_PATH):
        return

    print("Migrando checkpoint anterior para formato JSONL append-only...")
    try:
        with open(LEGACY_CHECKPOINT_PATH, "r", encoding="utf-8") as f:
            legacy = json.load(f)
        combos = legacy.get("combinations")
        results = legacy.get("results") or {}
        if combos and not os.path.exists(COMBOS_CACHE_PATH):
            with open(COMBOS_CACHE_PATH, "w", encoding="utf-8") as f:
                json.dump(combos, f, ensure_ascii=False)
        if results and not os.path.exists(RESULTS_JSONL_PATH):
            with open(RESULTS_JSONL_PATH, "w", encoding="utf-8") as f:
                for key, prods in results.items():
                    f.write(json.dumps({"k": key, "p": prods}, ensure_ascii=False, separators=(",", ":")) + "\n")
        print(f"Migrados {len(combos or [])} combinações e {len(results)} resultados já coletados.")
        os.remove(LEGACY_CHECKPOINT_PATH)
    except Exception as exc:
        print(f"Aviso ao migrar checkpoint antigo: {exc}")


def load_existing_results() -> Dict[str, List[Dict[str, Any]]]:
    results_map: Dict[str, List[Dict[str, Any]]] = {}
    if not os.path.exists(RESULTS_JSONL_PATH):
        return results_map
    with open(RESULTS_JSONL_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                results_map[obj["k"]] = obj["p"]
            except Exception:
                continue
    return results_map


async def discover_combinations(
    client: httpx.AsyncClient, sem: asyncio.Semaphore
) -> List[List[Any]]:
    """Descobre todas as tuplas [type, year, make, model] na API da Heliar."""
    t0 = time.time()
    types = await fetch_json(client, sem, "/api/fitment/types", {"sf_culture": CULTURE})
    if not types:
        raise RuntimeError("Não foi possível obter /api/fitment/types da Heliar.")
    print(f"[1/4] Tipos encontrados: {types}")

    year_tasks = [
        fetch_json(client, sem, "/api/fitment/years", {"sf_culture": CULTURE, "type": vtype})
        for vtype in types
    ]
    years_results = await asyncio.gather(*year_tasks)

    type_years: List[Tuple[str, int]] = []
    for vtype, ylist in zip(types, years_results):
        valid = []
        for y in (ylist or []):
            try:
                yi = int(y)
                if MIN_YEAR <= yi <= MAX_YEAR:
                    valid.append(yi)
            except (ValueError, TypeError):
                continue
        valid = sorted(set(valid))
        print(f"      {vtype}: {len(valid)} anos válidos ({valid[0] if valid else '-'}..{valid[-1] if valid else '-'})")
        for yi in valid:
            type_years.append((vtype, yi))

    print(f"[2/4] Consultando montadoras para {len(type_years)} pares (tipo, ano)...")
    make_tasks = [
        fetch_json(
            client,
            sem,
            "/api/fitment/makes",
            {"sf_culture": CULTURE, "type": vt, "year": y},
        )
        for vt, y in type_years
    ]
    makes_results = await asyncio.gather(*make_tasks)

    type_year_makes: List[Tuple[str, int, str]] = []
    for (vt, y), mlist in zip(type_years, makes_results):
        for mk in (mlist or []):
            if mk and str(mk).strip():
                type_year_makes.append((vt, y, str(mk).strip()))
    print(f"      {len(type_year_makes)} triplas (tipo, ano, marca) encontradas em {time.time() - t0:.1f}s")

    print(f"[3/4] Consultando modelos para {len(type_year_makes)} triplas...")
    combinations: List[List[Any]] = []
    batch_size = 250
    for i in range(0, len(type_year_makes), batch_size):
        batch = type_year_makes[i : i + batch_size]
        model_tasks = [
            fetch_json(
                client,
                sem,
                "/api/fitment/models",
                {"sf_culture": CULTURE, "type": vt, "year": y, "make": mk},
            )
            for vt, y, mk in batch
        ]
        models_results = await asyncio.gather(*model_tasks)
        for (vt, y, mk), mdlist in zip(batch, models_results):
            for md in (mdlist or []):
                if md and str(md).strip():
                    combinations.append([vt, y, mk, str(md).strip()])
        if (i + batch_size) % 1000 == 0 or i + batch_size >= len(type_year_makes):
            print(
                f"      Progresso modelos: {min(i + batch_size, len(type_year_makes))}/{len(type_year_makes)} "
                f"-> {len(combinations)} combinações ({time.time() - t0:.1f}s)"
            )

    with open(COMBOS_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(combinations, f, ensure_ascii=False)
    return combinations


async def hydrate_product_detail(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    detail_link: str,
) -> Dict[str, str]:
    """Busca ficha técnica complementar (ex: Garantia) na página de detalhes."""
    if not detail_link:
        return {}
    path = detail_link if detail_link.startswith("/") else f"/{detail_link}"
    if not path.startswith("/produtos/detalhes-do-produto"):
        path = f"/produtos/detalhes-do-produto{path}"
    url = f"{BASE_URL}{path}"
    extra: Dict[str, str] = {}
    try:
        async with sem:
            resp = await client.get(url, headers={**HEADERS, "Accept": "text/html"})
        if resp.status_code != 200:
            return extra
        soup = BeautifulSoup(resp.text, "html.parser")
        text = soup.get_text(" | ", strip=True)
        m_gar = re.search(r"Garantia\s*\|\s*([0-9]+\s*Meses?)", text, re.I)
        if m_gar:
            extra["Garantia"] = m_gar.group(1).strip()
        m_pol = re.search(r"Polaridade\s*\|\s*([^|]{2,40})", text, re.I)
        if m_pol:
            extra["Polaridade"] = m_pol.group(1).strip()
        m_rc = re.search(r"Reserva\s+de\s+Capacidade\s*\|\s*([^|]{1,30})", text, re.I)
        if m_rc:
            extra["RC"] = m_rc.group(1).strip()
    except Exception:
        pass
    return extra


async def build_final_catalog(
    client: httpx.AsyncClient,
    results_map: Dict[str, List[Dict[str, Any]]],
    hydrate: bool = True,
) -> Tuple[int, int, float]:
    """Compila o JSON final invertido (SKU -> specs + imagem + aplicações agrupadas)."""
    products: Dict[str, Dict[str, Any]] = {}
    app_years: Dict[str, Dict[Tuple[str, str, str], List[int]]] = defaultdict(lambda: defaultdict(list))

    for key, prods in results_map.items():
        parts = key.split("|", 3)
        if len(parts) != 4:
            continue
        vtype, year_str, make, model = parts
        try:
            year_int = int(year_str)
        except ValueError:
            continue

        for p in (prods or []):
            sku = normalize_sku(p.get("ProductSku") or "")
            if not sku:
                continue
            if sku not in products:
                raw_specs = p.get("Specs") or {}
                clean_specs = {
                    k: str(v).strip()
                    for k, v in raw_specs.items()
                    if v is not None and str(v).strip() != ""
                }
                detail_link = (p.get("DetailLink") or "").strip()
                if detail_link and not detail_link.startswith("http"):
                    if not detail_link.startswith("/produtos/detalhes-do-produto"):
                        d_path = detail_link if detail_link.startswith("/") else f"/{detail_link}"
                        detail_url = f"{BASE_URL}/produtos/detalhes-do-produto{d_path}"
                    else:
                        detail_url = f"{BASE_URL}{detail_link}"
                else:
                    detail_url = detail_link

                products[sku] = {
                    "sku": sku,
                    "title": (p.get("ProductTitle") or "").strip(),
                    "image": (p.get("PrimaryImageUrl") or "").strip(),
                    "detail_url": detail_url,
                    "detail_link": detail_link,
                    "specs": clean_specs,
                    "applications": [],
                }
            app_years[sku][(vtype, make, model)].append(year_int)

    if hydrate and products:
        print(f"Hidratando ficha técnica complementar para {len(products)} SKUs únicos...")
        hydrate_sem = asyncio.Semaphore(10)
        skus_list = list(products.keys())
        extra_list = await asyncio.gather(*[
            hydrate_product_detail(client, hydrate_sem, products[sku]["detail_link"])
            for sku in skus_list
        ])
        for sku, extra in zip(skus_list, extra_list):
            if extra:
                products[sku]["specs"].update(extra)

    total_apps = 0
    for sku, prod in products.items():
        prod.pop("detail_link", None)
        grouped_apps = []
        for (vtype, make, model), ylist in sorted(app_years[sku].items()):
            for y_start, y_end in group_years(ylist):
                grouped_apps.append(
                    {
                        "type": vtype,
                        "make": make,
                        "model": model,
                        "year_start": y_start,
                        "year_end": y_end,
                    }
                )
        prod["applications"] = grouped_apps
        total_apps += len(grouped_apps)

    sorted_products = {k: products[k] for k in sorted(products.keys())}
    final_payload = {
        "source": "https://www.heliar.com",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stats": {
            "total_skus": len(sorted_products),
            "total_applications": total_apps,
            "total_combinations_scanned": len(results_map),
        },
        "products": sorted_products,
    }

    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    tmp_out = OUTPUT_PATH + ".tmp"
    with open(tmp_out, "w", encoding="utf-8") as f:
        json.dump(final_payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_out, OUTPUT_PATH)
    size_kb = os.path.getsize(OUTPUT_PATH) / 1024.0
    return len(sorted_products), total_apps, size_kb


async def run_extraction(
    concurrency: int = 30,
    keep_checkpoint: bool = False,
    build_only: bool = False,
) -> None:
    t_start = time.time()
    migrate_legacy_checkpoint()

    sem = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=concurrency + 8, max_keepalive_connections=concurrency + 8)

    async with httpx.AsyncClient(headers=HEADERS, timeout=25.0, limits=limits, follow_redirects=True) as client:
        results_map = load_existing_results()

        if build_only:
            print(f"Modo --build-only: compilando {len(results_map)} registros já coletados...")
            n_skus, n_apps, size_kb = await build_final_catalog(client, results_map, hydrate=True)
            print(f"Catálogo gerado: {n_skus} SKUs, {n_apps} aplicações, {size_kb:.1f} KB -> {OUTPUT_PATH}")
            return

        if os.path.exists(COMBOS_CACHE_PATH):
            with open(COMBOS_CACHE_PATH, "r", encoding="utf-8") as f:
                combinations = json.load(f)
            print(f"Retomando cache: {len(combinations)} combinações ({len(results_map)} já coletadas).")
        else:
            combinations = await discover_combinations(client, sem)

        pending: List[Tuple[str, List[Any]]] = []
        for combo in combinations:
            key = f"{combo[0]}|{combo[1]}|{combo[2]}|{combo[3]}"
            if key not in results_map:
                pending.append((key, combo))

        print(f"[4/4] Consultando /api/products/find para {len(pending)} combinações pendentes (concurrency={concurrency})...")
        batch_size = 300
        done_initial = len(results_map)
        done_session = 0
        total = len(combinations)
        failed = 0
        t_loop = time.time()

        with open(RESULTS_JSONL_PATH, "a", encoding="utf-8") as out_jsonl:
            for i in range(0, len(pending), batch_size):
                batch = pending[i : i + batch_size]
                tasks = [
                    fetch_json(
                        client,
                        sem,
                        "/api/products/find",
                        {
                            "type": combo[0],
                            "year": combo[1],
                            "make": combo[2],
                            "model": combo[3],
                            "sf_culture": CULTURE,
                        },
                    )
                    for _, combo in batch
                ]
                responses = await asyncio.gather(*tasks)
                for (key, _), resp in zip(batch, responses):
                    if resp is None:
                        failed += 1
                        continue
                    prods = resp if isinstance(resp, list) else []
                    results_map[key] = prods
                    out_jsonl.write(
                        json.dumps({"k": key, "p": prods}, ensure_ascii=False, separators=(",", ":")) + "\n"
                    )
                    done_session += 1
                out_jsonl.flush()

                done_total = done_initial + done_session
                elapsed = time.time() - t_loop
                rate = (done_session / elapsed) if elapsed > 0 else 0
                eta = ((total - done_total) / rate) if rate > 0 else 0
                print(
                    f"      Progresso: {done_total}/{total} ({done_total * 100 / max(total, 1):.1f}%) "
                    f"| falhas={failed} | {rate:.1f} req/s | ETA ~{eta:.0f}s"
                )

        n_skus, n_apps, size_kb = await build_final_catalog(client, results_map, hydrate=True)
        print(
            f"\nCONCLUIDO em {time.time() - t_start:.1f}s!\n"
            f"  SKUs extraídos: {n_skus}\n"
            f"  Aplicações agrupadas: {n_apps}\n"
            f"  Arquivo salvo em: {OUTPUT_PATH} ({size_kb:.1f} KB)"
        )

        if not keep_checkpoint and failed == 0:
            for p in (COMBOS_CACHE_PATH, RESULTS_JSONL_PATH):
                if os.path.exists(p):
                    os.remove(p)
            print("  Arquivos temporários de checkpoint removidos.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Extrator do catálogo Heliar")
    parser.add_argument("--concurrency", type=int, default=30, help="Número de requisições simultâneas")
    parser.add_argument("--keep-checkpoint", action="store_true", help="Manter arquivos de checkpoint")
    parser.add_argument("--build-only", action="store_true", help="Compilar JSON final a partir do checkpoint atual")
    args = parser.parse_args()
    asyncio.run(
        run_extraction(
            concurrency=args.concurrency,
            keep_checkpoint=args.keep_checkpoint,
            build_only=args.build_only,
        )
    )
