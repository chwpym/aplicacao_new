---
name: bortec-integration
description: Conhecimento técnico e diretrizes da integração nativa com o catálogo oficial da Bortec Autopeças (bortec.com.br) via JetSmartFilters AJAX + SSR HTML (Discovery-Hydration).
---

# Bortec Integration (Site Oficial — WordPress / JetSmartFilters + SSR)

Esta skill documenta a arquitetura, endpoints, regras de extração e tratamento de edge cases do provedor nativo **BORTEC** (`backend/app/providers/bortec_provider.py`).

---

## 1. Arquitetura Geral (Discovery-Hydration)

O catálogo oficial da Bortec (`https://bortec.com.br/catalogo/`) roda sobre **WordPress + Elementor + JetEngine / JetSmartFilters** (protegido por Cloudflare, sem bloqueio para User-Agent padrão).

### Fase 1: Discovery (Busca Unificada via JetSmartFilters AJAX)
- **Contexto e Assinaturas:** A página `/catalogo/` embute o objeto JS `var JetSmartFilterSettings = {...};` contendo:
  - `queries["epro-loop-builder"]["catalogo-bortec"]` (incluindo `_jsf_query_signature` e `_jsf_query_context`)
  - `settings["epro-loop-builder"]["catalogo-bortec"]` (incluindo `jsf_signature`)
  - `props["epro-loop-builder"]["catalogo-bortec"]`
- **Cache com Auto-Refresh:** O contexto é mantido em cache de classe (`TTL = 600s` com `asyncio.Lock`). Se a chamada AJAX retornar sem o campo `pagination` (assinatura expirada), o provedor renova automaticamente o contexto em `/catalogo/` e refaz o POST.
- **Endpoint de Busca:** `POST https://bortec.com.br/wp-admin/admin-ajax.php` (`application/x-www-form-urlencoded`)
  - `action`: `jet_smart_filters`
  - `provider`: `epro-loop-builder/catalogo-bortec`
  - `query[_meta_query_bortec_busca_geral|search]`: termo de busca (aceita **código Bortec**, **código OEM**, **código equivalente** e **veículo**)
  - `defaults[...]`, `settings[...]`, `props[...]`: serializados no formato PHP via `_flatten_php`.
- **Variações de Busca:** Testa o termo original, versão compactada sem espaços/hífens (`BA8550`) e versão separada letra+número (`BA 8550`).
- **Priorização:** Match exato de slug ou título do card vai para o topo; limite de `MAX_PRODUCTS = 5` por consulta.
- **Fallback Direto:** Se o AJAX não retornar cards, tenta `GET /produtos/{slug}/` diretamente (ex: `/produtos/ba-8550/`).

### Fase 2: Hydration (Página SSR do Produto)
Cada card descoberto tem sua página `/produtos/{slug}/` hidratada em paralelo (`asyncio.gather`).

---

## 2. Mapeamento de Extração HTML

| Dado | Origem no HTML | Tratamento |
| :--- | :--- | :--- |
| **Código Peça** | `<h1>` (fallback: título do card / slug) | Uppercase (`BA 8550`) |
| **Descrição Produto** | Classe `categoria_produto-*` no card ou `<body>` | Mapeada via `CATEGORY_MAP` (`barras-axiais` → `BARRA AXIAL`, `bieletas` → `BIELETA`). Fallback por prefixo do código (`BA` → `BARRA AXIAL`, `BI` → `BIELETA`). |
| **Imagens** | `.elementor-widget-theme-post-featured-image img`, `.elementor-widget-image img` | Seleciona a maior largura do `srcset` (ou `src`), filtrando apenas `wp-content/uploads/` e ignorando logos/ícones. |
| **Ficha Técnica** | Container pai de `<h2>Dados Técnicos</h2>` | Pares `<h3>` (label) + `<p>` (valor): `COMPRIMENTO`, `ROSCA DA HASTE`, `ROSCA DO COPO`, etc. |
| **Veículos Compatíveis** | `table.jet-dynamic-table` (cabeçalhos com `montadora` e `veiculo`) | Mapeamento dinâmico por cabeçalho normalizado (sem acento): `Montadora` → `montadora`, `Veículo` → `modelo`, `Modelo` → `versao`, `Ano Inicial` → `ano_inicio`, `Ano Final` → `ano_fim`, `Sistema de Direção` → `direcao`, `Lado de Montagem` → `lado`, `Observações` → `observacao`, `Códigos Originais` → OEMs. |
| **Referências Equivalentes** | `table.jet-dynamic-table` (cabeçalhos com `fabricante` e `codigo/equivalente`) | Formato `FABRICANTE: CODIGO`, filtrando a própria marca `BORTEC` para evitar duplicidade. |

---

## 3. Edge Cases Conhecidos e Tratados

1. **Múltiplos Códigos Originais na Mesma Célula:** Alguns produtos (ex: `BA 8065`) trazem múltiplos OEMs separados por quebra de linha (`94 855 844\n45503-19215`). O parser `_parse_original_codes` divide por `[\r\n;,/]+` e gera uma entrada `MONTADORA: CODIGO` para cada um.
2. **OEM já Prefixado com a Montadora:** Alguns itens (ex: `BA 8402`) trazem `TOYOTA 45510-02220` na célula `Códigos Originais`. O parser detecta o prefixo da montadora e normaliza para `TOYOTA: 45510-02220` sem duplicar o nome da marca.
3. **Produto sem Taxonomia de Categoria:** Itens novos (ex: `BA 8306`) podem vir sem classe `categoria_produto-*`. O fallback por prefixo (`BA` → `BARRA AXIAL`) garante preenchimento consistente de `descricao_produto`.
4. **Produto sem Tabela de Aplicações:** Caso a tabela de veículos venha vazia, retorna 1 registro com `skip_automaker=True` contendo ficha técnica, imagem e referências.

---

## 4. Arquivos Relacionados

- Backend Provider: `backend/app/providers/bortec_provider.py`
- Registro Factory: `backend/app/providers/provider_factory.py` (`tipo == "bortec"`)
- Seed Oficial: `backend/app/data/initial_seed.json` (`tipo: "bortec"`)
- Frontend Form: `frontend_new/src/components/ProvedorForm.tsx`
- Frontend Playground: `frontend_new/src/pages/Playground.tsx`
- Clipboard (Ficha Técnica): `frontend_new/src/utils/clipboard.ts` (`FICHA TÉCNICA (BORTEC)`)
