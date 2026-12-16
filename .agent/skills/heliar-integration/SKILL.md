---
name: heliar-integration
description: Conhecimento técnico e diretrizes da integração nativa com o catálogo oficial de baterias Heliar (Clarios.Fitment) via índice JSON estático híbrido (GitHub Raw + Fallback Local) com busca dupla (código da bateria e nome/ano do veículo).
---

# Integração Heliar (Baterias Automotivas, Moto, Frota e Agrícola)

## 1. Arquitetura e Fonte de Dados

O site oficial da Heliar (`https://www.heliar.com`) utiliza o módulo **Sitefinity / `Clarios.Fitment`**, que expõe endpoints JSON públicos sem autenticação:

- `GET /api/fitment/types?sf_culture=pt-br` → `["Carro", "Agrícola", "Frota", "Moto"]`
- `GET /api/fitment/years?sf_culture=pt-br&type={type}`
- `GET /api/fitment/makes?sf_culture=pt-br&type={type}&year={year}`
- `GET /api/fitment/models?sf_culture=pt-br&type={type}&year={year}&make={make}`
- `GET /api/products/find?type={type}&year={year}&make={make}&model={model}&sf_culture=pt-br`

Como a API oficial só consulta no sentido **Veículo → Bateria** (e exige todos os 4 parâmetros), a integração utiliza uma **arquitetura de índice reverso JSON híbrido**:

1. **Extrator Incremental (`backend/scripts/extract_heliar_catalog.py`)**:
   - Varre todas as combinações válidas `(tipo, ano, marca, modelo)` no intervalo `1950..2030` (filtrando anos corrompidos como `1019` e `1696` presentes em `Frota`/`Moto`).
   - Usa `httpx.AsyncClient` concorrente + checkpoint **JSONL append-only** (`.heliar_results.jsonl`, retomável sem perda de progresso).
   - Agrupa anos contíguos por `(type, make, model)` em faixas `year_start`..`year_end`.
   - Hidrata a **Garantia** (e eventuais campos extras) na página `/produtos/detalhes-do-produto/{slug}` de cada SKU único.
   - Gera o arquivo compacto **`backend/app/data/heliar_catalog.json`** (~595 KB, 47 SKUs, ~6.089 aplicações agrupadas).

2. **Provedor Nativo (`backend/app/providers/heliar_provider.py` — `tipo = "heliar"`)**:
   - **Fonte Remota (GitHub Raw):** Se `config["url"]` apontar para um `.json` (padrão: `https://raw.githubusercontent.com/chwpym/aplicacao_new/main/backend/app/data/heliar_catalog.json`), baixa e mantém em cache na memória com **TTL de 1 hora** (`CACHE_TTL_SECONDS = 3600`) e cooldown de 10 minutos em caso de falha/404 (`REMOTE_RETRY_COOLDOWN_SECONDS = 600`).
   - **Fallback Local Automático:** Caso o GitHub esteja inacessível ou o arquivo ainda não tenha sido publicado na `main`, lê instantaneamente `backend/app/data/heliar_catalog.json` (com detecção automática de alteração por `mtime`).

---

## 2. Busca Dupla (Código da Bateria + Veículo/Ano)

O `HeliarProvider.buscar(termo)` suporta dois fluxos no mesmo campo de pesquisa:

1. **Por Código da Bateria** (ex: `HE60HD`, `HE-50GD`, `HAGM95MD`, `HEFB68HD`, `HTZ5L`):
   - Match exato (com/sem hífen e espaços), prefixo (`>= 3` chars) ou substring (`>= 4` chars) quando o termo tem 1 palavra.
   - Retorna todas as aplicações da bateria + ficha técnica completa + imagem HD.
2. **Por Nome do Veículo / Montadora / Ano** (ex: `ONIX 2020`, `VW GOL 2018`, `X3`, `COROLLA 2021`, `CG 160`):
   - Normaliza acentos e expande aliases (`VW` → `VOLKSWAGEN`, `GM` → `CHEVROLET`, `MB` → `MERCEDES`).
   - Filtra por intervalo `year_start <= ano <= year_end` quando um ano de 4 dígitos está presente no termo.
   - Prioriza **matches por palavra inteira** (evita misturar `GOL` com `GOLF`), ordenando por relevância e anos mais recentes.

---

## 3. Ficha Técnica e Padronização

Campos extraídos e padronizados para exibição na UI e bloco `FICHA TÉCNICA (HELIAR)` no `clipboard.ts`:
- `CAPACIDADE (C20)` / `CAPACIDADE (C10)` (em `AH`)
- `CCA` (em `A`)
- `DIMENSÕES (C X L X A)` + `COMPRIMENTO`, `LARGURA`, `ALTURA` (em `MM`)
- `GARANTIA` (ex: `24 MESES`)
- `observacao`: vazia para `Carro`; exibe o segmento (`MOTO`, `FROTA`, `AGRÍCOLA`) para os demais.

---

## 4. Atualização Periódica do Catálogo

Para atualizar o catálogo no futuro sem mexer no código do backend:
```bash
python backend/scripts/extract_heliar_catalog.py --concurrency 30
```
Em seguida, basta comitar e enviar o novo `backend/app/data/heliar_catalog.json` para a branch `main` no GitHub — o backend em produção atualizará o cache automaticamente na próxima expiração do TTL (1 hora).
