# Glossário Canônico PT-BR — QIF & Computação Acadêmica

Mantenha terminologia estritamente consistente entre texto principal, legendas e rótulos de figuras:

| Termo Original (EN) | Tradução Canônica (PT-BR) | Notas / Notação |
|---|---|---|
| hyper-distribution / hyper | hiperdistribuição / hiper | $[\pi \triangleright C]$, $\Delta \in \Dist^2\mathcal{X}$ |
| inner (distribution) | distribuição interna / *inner* | Ponto no simplex / vértice do poliedro |
| outer (distribution) | distribuição externa / *outer* | Pesos das distribuições internas |
| prior (distribution) | distribuição *a priori* / *prior* | $\pi \in \Dist\mathcal{X}$ |
| posterior (distribution) | distribuição *a posteriori* / *posterior* | Coluna/linha normalizada |
| point distribution | distribuição pontual | $[\state{a}]$ |
| sub-uniform distribution | distribuição subuniforme | Centro de aresta/subconjunto |
| channel | canal | Matriz $C : \mathcal{X} \chantype \mathcal{Y}$ |
| reduced channel / abstract channel | canal reduzido / canal abstrato | $A, B$ reduzidos |
| structural refinement | refinamento estrutural | $\srefines$ (`\srefines`) |
| refinement / post-processing | refinamento / pós-processamento | $\refines$ (`\refines`), $A \refines B$ |
| structural order | ordem estrutural | Antisimetria de refinamento |
| barycentric representation | representação baricêntrica | Coordenadas $(x_1, x_2, x_3)$ |
| convex hull | envoltória convexa | Região de refinamento |
| conic hull | envoltória cônica / cone convexo | Gerado por colunas de $A$ / $B$ |
| uncertainty / uncertainty measure | incerteza / medida de incerteza | Função côncava $U$ |
| conditional uncertainty | incerteza condicional | $\mathbb{E}[U(\text{inner})]$ |
| entropy | entropia | $H(\pi)$ |
| vulnerability | vulnerabilidade | $V_g(\pi)$ |
| gain function / loss function | função de ganho / função de perda | $g, \ell$ |
| expectation / expected value | esperança / valor esperado | $\mathbb{E}$ |
| center of mass | centro de massa | Baricentro = *prior* $\pi$ |
| Data-Processing Inequality (DPI) | desigualdade de processamento de dados (*DPI*) | Sem itálico exagerado em texto corrido |
| soundness | corretude | Com relação a refinamento |
| completeness | completude | Ordem sobre hiperdistribuições |
| antisymmetry | antissimetria | $A \srefines B \land B \srefines A \implies A = B$ |
| theorem / lemma / corollary / definition / example / exercise | Teorema / Lema / Corolário / Definição / Exemplo / Exercício | Usar ambientes `amsthm` numerados |
| proof | Demonstração | Encerrar com `\qifqed` |
