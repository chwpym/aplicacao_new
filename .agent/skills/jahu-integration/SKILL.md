---
name: jahu-integration
description: Diretrizes técnicas e padrões para integração do catálogo Jahu Borrachas na plataforma Zydon/Next.js SSR (b2b2.jahu.com.br), com referência ao legado WMW preservado.
---

# Jahu Borrachas (Zydon / Next.js SSR) Integration Skill

Este documento reúne o conhecimento técnico consolidado da integração nativa do catálogo da **Jahu Borrachas** (`https://b2b2.jahu.com.br`), migrado da antiga plataforma WMW (`b2b.jahu.com.br`) para a plataforma **Zydon** em **Next.js SSR**.

> **Cópia de segurança do legado WMW:** A implementação anterior (WMW com handshake `loginAcessoPublico` + `JSESSIONID`) está preservada intacta em `backend/app/providers/jahu_provider_wmw_legacy.py` caso seja necessário consultar ou reverter.

---

## 1. Visão Geral da Nova Plataforma (`b2b2.jahu.com.br`)
A nova loja virtual da Jahu opera em **Next.js App Router com SSR (Server-Side Rendering)** sobre a plataforma Zydon. Todo o catálogo de produtos é **100% público** (não exige login, senha, cookies de sessão ou handshake). Apenas preços ficam restritos a clientes autenticados.

### Fluxo Discovery-Hydration:
1. **Discovery (`GET /busca?q=<termo>`):** Retorna HTML SSR contendo os dados estruturados da busca no payload Next.js Flight (`self.__next_f.push([1, "..."])`), sob o marcador `"productsResponse":{"items":[...]}`.
   - A busca da Zydon já indexa `sku`, `attributes.BUSCA_CONVERSAO`, `attributes.REFERENCIA`, `attributes.REFFORNBUSCA`, `attributes.APELIDO`, `attributes.SINONIMO` e `long_description`.
   - Aceita códigos com ou sem hífen (ex: `752087` e `75208-7`), códigos de marcas distribuídas (ex: `LT70139` Axios) e códigos originais OEM (ex: `90530731`).
2. **Hydration (`GET /produto/<sku>`):** Retorna HTML SSR contendo o objeto completo sob o marcador `{"product":{"id":...},"similarProducts":[...]}` e o chunk RSC do `long_description`.

---

## 2. Técnicas Essenciais Implementadas

### A. Parse Seguro de Chunks Next.js Flight (RSC)
* **O Desafio:** Na página `/produto/<sku>`, o `long_description` do produto principal e o de cada item em `similarProducts` são armazenados como referências RSC (`"$62"`, `"$63"`, `"$64"`, etc.) em chunks `<hex_id>:T<hex_byte_len>,<conteudo>`. Se o HTML inteiro for varrido por regex sem resolver a referência exata, aplicações e códigos originais dos similares se misturam ao produto principal.
* **A Solução:** Mapear cada chunk `<hex_id>:T<hex_byte_len>,` usando contagem exata em **bytes UTF-8** para um dicionário `{"$<hex_id>": "<conteudo>"}` e resolver exclusivamente `product["long_description"]`.

### B. Filtro Anti-Fuzzy na Busca
* **O Desafio:** O motor de busca da Zydon usa `fuzziness: AUTO` e retorna dezenas de itens aproximados mesmo quando o código não existe.
* **A Solução:** Priorizar correspondência exata normalizada (`re.sub(r'[^A-Z0-9]', '', ...)`) em `sku` e nos campos `display_fields` (`Cód. `, `Cód. Jahu`). Como prioridade secundária, validar presença do termo limpo no `long_description` resolvido (tabelas de Número Original ou Conversão).

### C. Galeria de Imagens Pública (Zydon Files)
* O array `product["images"]` já lista apenas as fotos reais do produto (sem placeholders), com URLs públicas diretas:
  `https://portal.zydon.com.br/api/files/<UUID>/content?ingress=b2b2.jahu.com.br` (`200 OK`, `image/jpeg`).
* **Atenção:** A URL `https://api.zydon.com.br/api/sales/products/<sku>/image` sem assinatura (`sig`) retorna `401 Unauthorized`; sempre preferir `resource_file_url` de `product["images"]`.

### D. Extração das 3 Tabelas HTML do `long_description`
O `long_description` resolvido traz blocos `<div ...>TÍTULO</div><table ...>...</table>` padronizados:
1. **`Aplicações`:** `Montadora` | `Veículo` | `Modelo` | `Início` | `Término`
   - Limpar traços placeholders (`"-"`) para string vazia.
   - Aplicar `normalization_service.extrair_motorizacao(modelo_raw)` antes de chamar `self.formatar_resultado(...)`.
2. **`Número Original`:** `Seq` | `Código Original` | `Dt. Alteração` (combinado com `display_fields["Cód. Original"]` e prefixado como `ORIGINAL: <cod>`).
3. **`Conversão`:** `Seq` | `Fornecedor` | `Cód. Fornecedor` (formatado como `<FORNECEDOR>: <COD>`).

### E. Similares Nativos (`similarProducts`) e Marcas Distribuídas
* O campo `similarProducts` da página `/produto/<sku>` já entrega os equivalentes diretos da Jahu (ativando o **raio de similares** no frontend sem precisar de requisições extras de crossover).
* Para marcas distribuídas pela Jahu (ex: `AXIOS`, `URBA`, `VALCLEI`, `WEGA`) onde `brand != "JAHU"` e há `Cód. Fabricante` (ex: `LT70139`):
  - Definir `"codigo"` com o `Cód. Fabricante` (`LT70139`).
  - Incluir `JAHU: <sku>` (ex: `JAHU: 464409`) e `<MARCA>: <Cód. Fabricante>` nas referências cruzadas.
