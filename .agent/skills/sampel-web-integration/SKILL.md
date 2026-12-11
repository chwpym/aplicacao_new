---
name: sampel-web-integration
description: Conhecimento técnico e diretrizes da integração nativa com o catálogo oficial da Sampel (sampel.com.br) via Next.js SSR HTML (Discovery-Hydration).
---

# Sampel Web Integration (Site Oficial `sampel.com.br`)

Esta skill documenta a integração nativa com o catálogo oficial da **Sampel** (`https://www.sampel.com.br`), complementar ao provedor legado `sampel` (Busca na Rede).

---

## 1. Arquitetura de Extração (Discovery-Hydration SSR)

O portal oficial da Sampel roda em **Next.js App Router (SSR)**, entregando HTML completo sem necessidade de login, cookies de sessão ou Playwright.

1. **Discovery (`GET /produtos?q={codigo}`):**
   - Aceita código Sampel (SKU), código OEM, referência cruzada ou nome da peça.
   - Os cards de resultado usam a classe `.card` com links `<a href="/produtos/{SKU}">`.
   - Prioriza match exato de SKU quando presente e limita a hidratação paralela (`asyncio.gather`) a `MAX_PRODUCTS = 5` para manter baixa latência.
   - Fallback direto em `GET /produtos/{codigo}` caso a busca não retorne cards.

2. **Hydration (`GET /produtos/{SKU}`):**
   - **Metadados JSON-LD:** `<script type="application/ld+json">` (`@type: Product`) fornece `sku`, `name`, `gtin13` (EAN) e `image`.
   - **Aplicações (`#pan-apl #apl-list div.mk`):**
     - `<h2>`: Montadora (ex: `Chevrolet`, `Ford`, `Hyundai`).
     - `ul > li`: primeiro `<span>` contém `<b>Modelo</b>` seguido de detalhes/versão/motor e sufixo de segmento (`· CARROS`, `· SUV`, `· UTILITÁRIOS`, etc.), que é removido via regex `VEHICLE_SEGMENT_RE`.
     - `span.yr`: intervalo de anos no formato `2012 / 2022` ou `2017 / ...` (`...` é convertido em `ano_fim = ""`).
   - **Ficha Técnica (`#pan-ficha dl.specs`):**
     - Pares `<dt>` / `<dd>` com `LINHA`, `CATEGORIA`, `POSIÇÃO`, `LADO`, `PESO LÍQUIDO`, `EMBALAGEM`, `CÓDIGO DE BARRAS`, `NCM`, `DESTAQUE`.
     - `POSIÇÃO` e `LADO` também populam diretamente os campos homônimos do resultado.
   - **OEM e Referências Cruzadas (`#pan-oem .codebox`):**
     - `Código Sampel` -> `codigo`.
     - `Código OEM` -> formatados como `ORIGINAL: {codigo}` para compatibilidade com `generateUniqueReferences` em `clipboard.ts`.
     - `Referências cruzadas` -> formatadas como `SIMILAR: {codigo}` (exceto se já vierem no formato `MARCA: CODIGO`).
   - **Observação Técnica (`#pan-desc`):**
     - Captura parágrafos iniciados por `Atenção`, `Obs` ou `Importante`.
   - **Imagens:**
     - Captura `<img>` dentro de `<main>` excluindo `#relacionados` e logos `.svg`, prefixando `/bnr-img/...` com `https://www.sampel.com.br`.

---

## 2. Registro nas Camadas do Sistema

- **Backend Provider:** `backend/app/providers/sampel_web_provider.py` (`SampelWebProvider`)
- **Factory:** `tipo == "sampel_web"` em `backend/app/providers/provider_factory.py`
- **Banco / Seed:** `SAMPEL (Site Oficial)` (`tipo: sampel_web`) em `backend/catalogo.db` e `backend/app/data/initial_seed.json`
- **Frontend:**
  - `frontend_new/src/components/ProvedorForm.tsx` (`<option value="sampel_web">Sampel Site Oficial (Nativo)</option>`)
  - `frontend_new/src/pages/Playground.tsx` (`API_OPTIONS`: `sampel_web`)
  - `frontend_new/src/utils/clipboard.ts` (`FICHA TÉCNICA (SAMPEL)`)
