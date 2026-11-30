"""
Vertical conteudo_categoria: o que dizem as paginas que os assistentes de IA
citam no lugar da CassiAI, em cada uma das 14 categorias do painel GEO.

Para cada pagina (home e produto dos lideres, URL exata citada pelo assistente
quando o painel guardou, comparativos de terceiros achados por busca) extrai:
termo de categoria, metodologias, tipos de projeto, verticais, atributos
prometidos, perguntas de FAQ literais, provas, formato e um trecho definidor de
ate 40 palavras, citado e conferido contra o texto guardado.

Reaproveita o padrao de duvidas_mercado: CachePaginas (robots.txt, pausa por
dominio, retomada pelo disco, bloqueio vira "not accessible"), extracao por
padroes de linguagem quando LLM_PROVIDER=manual, extracao por LLM quando houver
provedor (com o mesmo conferidor literal), schema proprio e validador.

O consolidado em markdown compara as perguntas dos lideres com o FAQ atual de
cada produto (faq.py no cassiai-product-sites ou o site no ar, para Deskor,
Survey QA e Review Pulse) e fecha cada categoria com as pautas escritas pelo
operador no bloco "consolidado" da vertical.
"""

from __future__ import annotations

import ast
import json
import os
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from scraper_lab.llm import provedor_ativo
from scraper_lab.pipeline import gravar_json, ler_json
from scraper_lab.sinteticos_paginas import (
    CachePaginas,
    Pagina,
    canonica,
    casa_dominio,
    citacao_confere,
    dominio,
    normalizar,
    registravel,
)

RAIZ = Path(__file__).resolve().parents[2]
VERTICAIS = RAIZ / "verticais"
HOJE = date.today().isoformat()
MAX_PALAVRAS_TRECHO = 40


def _expandir(caminho: str) -> Path:
    p = Path(os.path.expanduser(caminho))
    return p if p.is_absolute() else RAIZ / p


# --------------------------------------------------------------------------
# Configuracao e plano
# --------------------------------------------------------------------------

def carregar_config(vid: str = "conteudo_categoria") -> dict:
    cfg = json.loads((VERTICAIS / f"{vid}.json").read_text(encoding="utf-8"))
    cfg["_cache"] = RAIZ / "dados" / "cache" / cfg["saida"]
    cfg["_saida"] = RAIZ / "dados" / "saida" / cfg["saida"]
    return cfg


def carregar_schema(cfg: dict) -> dict:
    return json.loads(_expandir(cfg["schema"]).read_text(encoding="utf-8"))


def nomes_proibidos(cfg: dict) -> list[str]:
    caminho = _expandir(cfg.get("clientes_nunca_citar", ""))
    if caminho.is_file():
        return [n for n in json.loads(caminho.read_text(encoding="utf-8")).get("nomes", []) if n]
    return []


def nomes_concorrentes(cfg: dict) -> list[str]:
    """Todo fornecedor e fonte de terceiros citado na vertical. Serve para
    barrar nome de concorrente nas pautas de texto publico."""
    nomes = set()
    for cat in cfg["categorias"].values():
        for p in cat["paginas"]:
            for parte in re.split(r"[()]", p["fornecedor"]):
                parte = parte.strip()
                if len(parte) >= 3:
                    nomes.add(parte)
    return sorted(nomes, key=str.lower)


def urls_do_painel(cfg: dict) -> dict[str, list[dict]]:
    """URLs exatas de concorrente que os assistentes usaram, quando a rodada
    de 30/11 ja gravou o campo. So leitura; arquivo ausente devolve vazio."""
    painel = cfg.get("painel", {})
    base = _expandir(painel.get("brutos_urls", ""))
    perguntas_arq = _expandir(painel.get("perguntas", ""))
    if not base.is_dir() or not perguntas_arq.is_file():
        return {}
    produto_da = {p["id"]: p["produto"] for p in json.loads(perguntas_arq.read_text(encoding="utf-8"))["perguntas"]}
    campo = painel.get("campo_urls", "urls_concorrentes")
    saida: dict[str, list[dict]] = defaultdict(list)
    for assistente in painel.get("assistentes_urls", []):
        arq = base / f"{assistente}.json"
        if not arq.is_file():
            continue
        try:
            dados = json.loads(arq.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        for r in dados.get("respostas", []):
            cat = produto_da.get(r.get("id"))
            if cat not in cfg["categorias"]:
                continue
            for u in r.get(campo, []) or []:
                url = u.get("url") if isinstance(u, dict) else str(u)
                if not url or not re.match(r"^https?://", url) or "cassiai.com" in url:
                    continue
                saida[cat].append({"url": url, "fornecedor": (u.get("fornecedor") if isinstance(u, dict) else "")
                                   or registravel(url), "tipo_pagina": "", "origem": "painel_url_exata",
                                   "assistente": assistente})
    return dict(saida)


def plano_paginas(cfg: dict, teto: int | None = None) -> dict[str, list[dict]]:
    """Paginas por categoria: URL exata do painel primeiro, depois as da
    vertical. Corta no teto global intercalando categorias, para nenhuma
    ficar sem pagina."""
    teto = teto or cfg["teto_paginas"]
    painel = urls_do_painel(cfg)
    filas: dict[str, list[dict]] = {}
    vistas: set[str] = set()
    for slug, cat in cfg["categorias"].items():
        fila = []
        for p in painel.get(slug, []) + cat["paginas"]:
            u = canonica(p["url"])
            chave = (slug, u)
            if chave in vistas:
                continue
            vistas.add(chave)
            fila.append({**p, "url": u})
        filas[slug] = fila
    saida: dict[str, list[dict]] = {s: [] for s in filas}
    total = 0
    while total < teto and any(filas.values()):
        for s in filas:
            if filas[s] and total < teto:
                saida[s].append(filas[s].pop(0))
                total += 1
    return saida


# --------------------------------------------------------------------------
# Lexicos
# --------------------------------------------------------------------------

def _rx_termo(t: str) -> re.Pattern:
    t = t.lower().strip()
    borda_ini = r"\b" if re.match(r"\w", t) else ""
    borda_fim = r"\b" if re.search(r"\w$", t) and not t.endswith(("-", "%")) else ""
    return re.compile(borda_ini + re.escape(t) + borda_fim, re.I)


def contar_lexico(texto: str, lexico: dict[str, list[str]]) -> dict[str, int]:
    """Rotulo -> ocorrencias de qualquer sinonimo (palavra inteira)."""
    saida = {}
    for rotulo, sinonimos in lexico.items():
        n = sum(len(_rx_termo(s).findall(texto)) for s in sinonimos)
        if n:
            saida[rotulo] = n
    return saida


def contar_radical(texto: str, lexico: dict[str, list[str]]) -> dict[str, int]:
    """Como contar_lexico, mas o sinonimo pode ser comeco de palavra
    (transcri casa transcription e transcribe)."""
    t = texto.lower()
    saida = {}
    for rotulo, radicais in lexico.items():
        n = 0
        for r in radicais:
            r = r.lower()
            ini = r"\b" if re.match(r"\w", r) else ""
            n += len(re.findall(ini + re.escape(r), t))
        if n:
            saida[rotulo] = n
    return saida


def rotulos(contagem: dict[str, int], minimo: int = 1) -> list[str]:
    return [k for k, v in sorted(contagem.items(), key=lambda kv: (-kv[1], kv[0])) if v >= minimo]


# --------------------------------------------------------------------------
# Extracao por padroes
# --------------------------------------------------------------------------

_RUIDO = re.compile(
    r"(cookie|subscribe|newsletter|sign[ -]?up|log ?in|privacy policy|terms of|accept all|contact us|"
    r"all rights reserved|read more|share this|follow us|skip to|javascript|your browser|©|copyright|"
    r"ready to (get started|see|try|transform)|want to (learn|see|know) more|questions\?$|any questions|"
    r"book a (demo|call)|request a demo|schedule a demo|talk to (sales|us)|get in touch|"
    r"was this (article|page) helpful|did this answer|still need help|what can we help|looking for something|"
    r"connected papers|litmaps|the explorer\?|scite|bibliographic|influence flower|core recommender|what is your zip|"
    r"rate your experience)",
    re.I)
_COMECO_PERGUNTA = re.compile(
    r"^(how|what|why|can|could|should|is|are|does|do|did|will|when|which|who|where|whats|what's|"
    r"como|qual|quais|o que|por que|posso|devo|cómo|qué|por qué|cuál|puedo)\b", re.I)
_PROVA = re.compile(
    r"(\d[\d,.]*\s?%|\b\d+(\.\d+)?x\b|\b\d[\d,.]*\+?\s?(k|m|million|billion|mil)?\s*\+?\s*"
    r"(customers|clients|brands|companies|organizations|organisations|users|teams|events|attendees|"
    r"participants|countries|markets|languages|respondents|studies|projects|interviews|stores|locations|"
    r"reviews|researchers|meetings|hours|questions|universities)\b|trusted by|used by|loved by|"
    r"iso[ -]?27001|soc ?2|gdpr|hipaa|ccpa|rated \d|\b\d\.\d\s?(/|out of)\s?5|\bg2\b|capterra|award|"
    r"leader in|fortune \d+|case study|peer[- ]reviewed|accuracy of|correlat)", re.I)
# promocao e preco nao sao prova
_PROMO = re.compile(r"(\d+% off|\boff until\b|\bwith code\b|\bcoupon\b|\bdiscount\b|\bsale\b|\bpricing\b|"
                    r"\$\s?\d|€\s?\d|£\s?\d|per (editor|user|seat|month)|annual billing|free trial|black ?friday|"
                    r"cyber (week|monday))", re.I)
_DEFINE = re.compile(r"\b(is an?|is the|are an?|refers to|helps|lets|enables|allows|platform|software|tool|"
                     r"solution|means|é uma?|es una?)\b", re.I)
_LOGO = re.compile(r"^(.{2,40}?)\s*(logo|logotipo)$", re.I)
_VIDEO = re.compile(r"(youtube\.com|youtu\.be|vimeo\.com|wistia|vidyard|loom\.com|player\.|\.mp4|\.webm)", re.I)
_LISTA = re.compile(r"^(#?\d{1,2}[.):]|top \d+|\d{1,2}\s*[-–]\s)\s*\S", re.I)


def _linhas(p: Pagina) -> list[str]:
    return [normalizar(x) for x in p.texto.split("\n") if normalizar(x)]


def perguntas_jsonld(p: Pagina) -> list[str]:
    saida = []

    def andar(no):
        if isinstance(no, list):
            for x in no:
                andar(x)
        elif isinstance(no, dict):
            tipo = no.get("@type")
            tipos = tipo if isinstance(tipo, list) else [tipo]
            if "Question" in tipos and isinstance(no.get("name"), str):
                saida.append(normalizar(no["name"]))
            for v in no.values():
                if isinstance(v, (list, dict)):
                    andar(v)

    andar(p.jsonld)
    return saida


def extrair_perguntas(p: Pagina, limite: int = 30) -> list[str]:
    """Perguntas literais: JSON-LD FAQPage primeiro, depois linhas que
    terminam em interrogacao e parecem pergunta de FAQ."""
    vistas, saida = set(), []
    candidatas = perguntas_jsonld(p)
    for linha in _linhas(p):
        if linha.endswith("?") and 15 <= len(linha) <= 220:
            candidatas.append(linha)
        elif "?" in linha and len(linha) <= 400:
            # pergunta seguida da resposta na mesma linha
            m = re.match(r"^(.{15,200}?\?)\s", linha)
            if m and _COMECO_PERGUNTA.match(m.group(1)):
                candidatas.append(m.group(1))
    for q in candidatas:
        q = re.sub(r"^(q[:.]|\d{1,2}[.)])\s*", "", q).strip()
        if not _COMECO_PERGUNTA.match(q) or _RUIDO.search(q) or len(q) < 15:
            continue
        k = q.lower()
        if k not in vistas:
            vistas.add(k)
            saida.append(q)
    return saida[:limite]


def extrair_provas(p: Pagina, limite: int = 8) -> list[str]:
    saida, vistas = [], set()
    for linha in _linhas(p) + list(p.frases()):
        if not 12 <= len(linha) <= 240 or linha.endswith("?") or _RUIDO.search(linha):
            continue
        if _PROVA.search(linha) and not _PROMO.search(linha):
            k = linha.lower()
            if k not in vistas:
                vistas.add(k)
                saida.append(linha)
        if len(saida) >= limite:
            break
    logos = []
    for alt in p.alts:
        m = _LOGO.match(alt.strip())
        if m and m.group(1).lower() not in {"company", "client", "customer", "our", "the"}:
            logos.append(m.group(1).strip(" -|"))
    logos = list(dict.fromkeys(logos))
    if len(logos) >= 2:
        saida.append("logos de cliente: " + ", ".join(logos[:10]))
    return saida[: limite + 1]


def extrair_atributos(p: Pagina, cat: dict, cfg: dict, limite: int = 10) -> list[str]:
    """Linhas curtas que prometem funcao ou ganho: tem verbo ou substantivo de
    funcionalidade e tocam o vocabulario da categoria."""
    rx = re.compile(cfg["padroes_atributo"], re.I)
    termos = [t.lower() for t in cat["termos_categoria"]] + \
        [s.lower() for sin in cat["metodologias"].values() for s in sin]
    candidatos = []
    for linha in _linhas(p):
        if not 25 <= len(linha) <= 200 or linha.endswith("?") or _RUIDO.search(linha):
            continue
        if linha.isupper() or linha.count("|") >= 2 or re.search(r"https?://", linha):
            continue
        hits = len(rx.findall(linha))
        if not hits:
            continue
        rel = sum(1 for t in termos if t in linha.lower())
        nota = hits + 2 * rel - len(linha) / 150
        candidatos.append((nota, linha))
    candidatos.sort(key=lambda x: -x[0])
    saida, vistos = [], set()
    for _n, l in candidatos:
        k = l.lower()[:60]
        if k not in vistos:
            vistos.add(k)
            saida.append(l)
        if len(saida) >= limite:
            break
    return saida


def _cortar_palavras(frase: str, n: int = MAX_PALAVRAS_TRECHO) -> str:
    palavras = frase.split()
    return frase if len(palavras) <= n else " ".join(palavras[:n])


def extrair_termo_e_trecho(p: Pagina, cat: dict) -> tuple[str, str]:
    termos = [t.lower() for t in cat["termos_categoria"]]

    def placar(f: str) -> int:
        fl = f.lower()
        return sum(2 for t in termos if t in fl) + (1 if _DEFINE.search(f) else 0)

    topo = [p.meta.get("og:title", ""), *p.h1, p.meta.get("description", ""),
            p.meta.get("og:description", ""), p.titulo]
    topo = [normalizar(x.split(" ; ")[0]) for x in topo if x]
    com_termo = [t for t in topo if any(x in t.lower() for x in termos)]
    termo = (com_termo or topo or [""])[0][:200]

    candidatas = [normalizar(x.split(" ; ")[0]) for x in (p.meta.get("description", ""), p.meta.get("og:description", ""))
                  if x] + [f for f in p.frases()[:120] if 40 <= len(f) <= 400 and not _RUIDO.search(f)]
    melhor, nota = "", -1
    for i, f in enumerate(candidatas):
        n = placar(f) - i / 200
        if n > nota:
            melhor, nota = f, n
    return termo, _cortar_palavras(melhor)


def extrair_formato(p: Pagina, perguntas: list[str], provas: list[str]) -> list[str]:
    linhas = _linhas(p)
    texto = p.texto.lower()
    fmt = []
    faqpage = any("FAQPage" in json.dumps(b) for b in p.jsonld)
    if faqpage or len(perguntas) >= 4 or re.search(r"\b(faq|frequently asked)", texto):
        fmt.append("FAQ")
    rotulos_tabela = sum(1 for l in linhas if re.match(r"^(best for|pricing|price|pros|cons|key features|ideal for|"
                                                      r"standout feature|rating|g2 rating|free plan|limitations)\b", l, re.I))
    if rotulos_tabela >= 4 or "comparison table" in texto or re.search(r"\bvs\.?\b", p.titulo.lower()):
        fmt.append("tabela comparativa")
    if sum(1 for l in linhas if _LISTA.match(l) and len(l) < 90) >= 4 or re.search(r"\b(best|top)\s+\d+\b", p.titulo.lower()):
        fmt.append("lista ranqueada")
    if any(_VIDEO.search(u) for u in p.iframes) or any(_VIDEO.search(l["href"]) for l in p.links[:400]):
        fmt.append("vídeo")
    if "calculator" in texto or any("calculator" in l["texto"].lower() for l in p.links):
        fmt.append("calculadora")
    if len(re.findall(r"\btemplates?\b", texto)) >= 2:
        fmt.append("template")
    if re.search(r"case stud(y|ies)|customer stor(y|ies)|success stor", texto):
        fmt.append("estudo de caso")
    if re.search(r"(book|request|get|watch|take) a (demo|tour)|interactive demo|product tour|free trial|try (it )?(for )?free", texto):
        fmt.append("demonstração")
    if re.search(r"\b\d\.\d\s?(/|out of)\s?5\b|\breviews? on (g2|capterra)|\bg2\b", texto):
        fmt.append("avaliações")
    return fmt


def tipo_inferido(url: str, titulo: str) -> str:
    d = dominio(url)
    if casa_dominio(url, "g2.com") or casa_dominio(url, "capterra.com") or casa_dominio(url, "trustradius.com"):
        return "review G2/Capterra"
    if re.search(r"(arxiv\.org|doi\.org|jmir\.org|pubmed|mdpi\.com|sagepub|\.edu$|\.ac\.[a-z]{2}$)", d):
        return "acadêmico"
    if casa_dominio(url, "youtube.com") or casa_dominio(url, "vimeo.com"):
        return "vídeo"
    if d.startswith(("docs.", "help.", "support.", "learn.", "intercom.help")):
        return "documentação"
    caminho = url.lower()
    if re.search(r"\b(best|top \d+|alternatives|vs\b|compare)", titulo.lower()):
        return "comparativo/listicle"
    if re.search(r"case-stud|customer-stor|/customers/", caminho):
        return "caso"
    if re.search(r"/(blog|insights|resources|articles|learn|post)/", caminho):
        return "blog"
    return "produto"


def extrair_padroes(p: Pagina, cat: dict, cfg: dict) -> dict:
    texto = " ".join([p.titulo, *p.h1, p.meta.get("description", ""), p.texto])
    perguntas = extrair_perguntas(p)
    provas = extrair_provas(p)
    termo, trecho = extrair_termo_e_trecho(p, cat)
    metod = {**contar_lexico(texto, cfg.get("metodologias_globais", {})), **contar_lexico(texto, cat["metodologias"])}
    return {
        "titulo": p.titulo[:200],
        "termo_categoria": termo,
        "metodologias": rotulos(metod),
        "tipos_de_projeto": rotulos(contar_lexico(texto, cat["tipos_de_projeto"])),
        "verticais": rotulos(contar_lexico(texto, cfg["verticais_lexico"])),
        "atributos_prometidos": extrair_atributos(p, cat, cfg),
        "atributos_categoria": rotulos(contar_radical(texto, cat["atributos_lexico"])),
        "perguntas_respondidas": perguntas,
        "provas": provas,
        "formato": extrair_formato(p, perguntas, provas),
        "trecho_definidor": {"valor": trecho, "url": p.url},
    }


# --------------------------------------------------------------------------
# Extracao por LLM (quando houver provedor)
# --------------------------------------------------------------------------

def extrair_llm(p: Pagina, cat: dict, base: dict) -> dict:
    """O LLM propoe termo, atributos, perguntas e trecho. Pergunta e trecho
    que nao estiverem literais na pagina caem; o resto da extracao por padroes
    continua valendo para os campos que o LLM nao preencher."""
    from scraper_lab.duvidas_mercado import _chat

    pedido = (f"Categoria: {cat['categoria_pt']}. Leia a página e responda só um JSON com as chaves "
              f"termo_categoria (frase da página que define a categoria), atributos_prometidos (até 10 frases curtas), "
              f"perguntas_respondidas (perguntas de FAQ, copiadas literalmente), provas (números, casos, certificações, "
              f"copiados), trecho_definidor (até 40 palavras copiadas literalmente).\n\nPÁGINA {p.url}\n{p.texto[:24000]}")
    bruto = _chat(pedido)
    m = re.search(r"\{.*\}", bruto, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        return base
    val = p.texto_validacao()
    out = dict(base)
    if isinstance(d.get("termo_categoria"), str) and d["termo_categoria"].strip():
        out["termo_categoria"] = normalizar(d["termo_categoria"])[:200]
    for campo in ("atributos_prometidos", "provas"):
        if isinstance(d.get(campo), list) and d[campo]:
            out[campo] = [normalizar(str(x))[:200] for x in d[campo]][:10]
    if isinstance(d.get("perguntas_respondidas"), list):
        lit = [normalizar(str(q)) for q in d["perguntas_respondidas"] if citacao_confere(str(q), val)]
        out["perguntas_respondidas"] = list(dict.fromkeys(base["perguntas_respondidas"] + lit))[:30]
    t = _cortar_palavras(normalizar(str(d.get("trecho_definidor", ""))))
    if t and citacao_confere(t, val):
        out["trecho_definidor"] = {"valor": t, "url": p.url}
    return out


# --------------------------------------------------------------------------
# FAQ atual da CassiAI
# --------------------------------------------------------------------------

def perguntas_faq_py(arquivo: Path, idioma: str = "en") -> list[str]:
    """Le FAQ["en"] = [(pergunta, resposta), ...] por AST, sem executar o modulo."""
    if not arquivo.is_file():
        return []
    arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
    for no in ast.walk(arvore):
        if isinstance(no, ast.Assign) and len(no.targets) == 1:
            alvo = no.targets[0]
            if (isinstance(alvo, ast.Subscript) and isinstance(alvo.value, ast.Name) and alvo.value.id == "FAQ"
                    and isinstance(alvo.slice, ast.Constant) and alvo.slice.value == idioma):
                try:
                    itens = ast.literal_eval(no.value)
                except ValueError:
                    return []
                return [normalizar(i[0]) for i in itens if isinstance(i, (list, tuple)) and i]
    return []


def faq_da_categoria(cfg: dict, slug: str, paginas: CachePaginas) -> tuple[str, list[str]]:
    faq = cfg["categorias"][slug]["faq"]
    if faq["tipo"] == "faq_py":
        arq = _expandir(cfg["faqs_cassiai"]["raiz"]) / faq["pasta"] / "faq.py"
        return str(arq), perguntas_faq_py(arq, cfg["faqs_cassiai"].get("idioma", "en"))
    p = paginas.abrir(faq["url"])
    return faq["url"], (extrair_perguntas(p, limite=80) if p.ok else [])


# --------------------------------------------------------------------------
# Comparacao de perguntas
# --------------------------------------------------------------------------

_STOP = {"what", "which", "when", "where", "does", "with", "your", "that", "this", "from", "have", "will", "into",
         "about", "best", "there", "their", "they", "them", "than", "then", "used", "using", "make", "most", "more",
         "should", "would", "could", "much", "many", "need", "tool", "tools", "software", "platform", "help", "work",
         "works", "between", "other", "doing", "take", "like", "only", "also", "some", "each", "every", "without",
         "after", "before", "over", "being", "were", "these", "those", "here", "just", "very", "such", "while"}


def tokens(frase: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-záéíóúãõâêôçñ]{4,}", frase.lower()) if w not in _STOP}


def cobertura(pergunta: str, faq: list[str]) -> float:
    """Fracao das palavras da pergunta do concorrente que a melhor pergunta
    do nosso FAQ ja cobre."""
    a = tokens(pergunta)
    if not a:
        return 1.0
    return max((len(a & tokens(f)) / len(a) for f in faq), default=0.0)


def relevante(pergunta: str, cat: dict) -> bool:
    raiz = set()
    for t in cat["termos_categoria"] + cat["palavras_do_cliente"] + \
            [s for v in cat["metodologias"].values() for s in v] + \
            [s for v in cat["tipos_de_projeto"].values() for s in v] + \
            [s for v in cat["atributos_lexico"].values() for s in v]:
        raiz |= tokens(t)
    return len(tokens(pergunta) & raiz) >= 1


def lacunas_de_faq(paginas_ext: list[dict], faq: list[str], cat: dict, limiar: float = 0.5,
                   limite: int = 15) -> list[dict]:
    """Perguntas dos lideres que o FAQ da CassiAI nao responde. Agrupa
    perguntas parecidas de fontes diferentes e ordena pela repeticao."""
    grupos: list[dict] = []
    for pe in paginas_ext:
        for q in pe["perguntas_respondidas"]:
            if not relevante(q, cat) or cobertura(q, faq) >= limiar:
                continue
            tq = tokens(q)
            alvo = None
            for g in grupos:
                tg = tokens(g["pergunta"])
                if tq and tg and len(tq & tg) / min(len(tq), len(tg)) >= 0.6:
                    alvo = g
                    break
            if alvo is None:
                grupos.append({"pergunta": q, "fontes": {registravel(pe["url"])}, "urls": {pe["url"]},
                               "cobertura": round(cobertura(q, faq), 2)})
            else:
                alvo["fontes"].add(registravel(pe["url"]))
                alvo["urls"].add(pe["url"])
    grupos.sort(key=lambda g: (-len(g["fontes"]), g["cobertura"], len(g["pergunta"])))
    return [{**g, "fontes": sorted(g["fontes"]), "urls": sorted(g["urls"])} for g in grupos[:limite]]


# --------------------------------------------------------------------------
# Corrida
# --------------------------------------------------------------------------

class Corrida:
    def __init__(self, cfg: dict, *, saida: Path | None = None, teto: int | None = None):
        self.cfg = cfg
        self.saida = Path(saida) if saida else cfg["_saida"]
        self.plano = plano_paginas(cfg, teto)
        self.paginas = CachePaginas(cfg["_cache"], cfg.get("bloqueios_conhecidos"))
        self.proibidos = nomes_proibidos(cfg)
        self.concorrentes = nomes_concorrentes(cfg)
        self.llm_chamadas = 0
        p = provedor_ativo()
        self.usar_llm = p.pronto and p.nome != "manual"
        self.motor = (f"extração por LLM ({p.nome}) com conferência literal" if self.usar_llm
                      else "extração por padrões de linguagem e léxico da categoria (sem LLM)")

    def arquivo(self, slug: str) -> Path:
        return self.saida / f"{slug}.json"

    def total_planejado(self) -> int:
        return sum(len(v) for v in self.plano.values())


def registro_vazio(item: dict, p: Pagina) -> dict:
    return {"url": item["url"], "fornecedor": item["fornecedor"],
            "tipo_pagina": item.get("tipo_pagina") or tipo_inferido(item["url"], p.titulo),
            "origem": item["origem"], "estado": p.estado or "erro", "motivo": p.motivo or "",
            "titulo": p.titulo[:200], "termo_categoria": "", "metodologias": [], "tipos_de_projeto": [],
            "verticais": [], "atributos_prometidos": [], "atributos_categoria": [], "perguntas_respondidas": [],
            "provas": [], "formato": [], "trecho_definidor": {"valor": "", "url": item["url"]}}


def montar_categoria(corrida: Corrida, slug: str) -> dict:
    cfg = corrida.cfg
    cat = cfg["categorias"][slug]
    registros, bloqueados = [], []
    for item in corrida.plano[slug]:
        p = corrida.paginas.abrir(item["url"])
        reg = registro_vazio(item, p)
        if p.ok:
            ext = extrair_padroes(p, cat, cfg)
            if corrida.usar_llm:
                try:
                    ext = extrair_llm(p, cat, ext)
                    corrida.llm_chamadas += 1
                except Exception as e:  # LLM fora do ar nao derruba a corrida
                    reg["motivo"] = f"LLM falhou ({type(e).__name__}); ficou a extração por padrões"
            reg.update(ext)
            if not item.get("tipo_pagina"):
                reg["tipo_pagina"] = tipo_inferido(item["url"], p.titulo)
        else:
            bloqueados.append(f"{dominio(item['url'])}: {p.estado} ({p.motivo}) em {item['url']}")
        registros.append(reg)
    fonte, faq = faq_da_categoria(cfg, slug, corrida.paginas)
    return {
        "meta": {"categoria": slug, "nome": cat["nome"], "categoria_pt": cat["categoria_pt"], "data_captura": HOJE,
                 "paginas_planejadas": len(corrida.plano[slug]),
                 "paginas_lidas": sum(1 for r in registros if r["estado"] == "ok"),
                 "motor": corrida.motor, "bloqueados": sorted(set(bloqueados))},
        "faq_cassiai": {"fonte": fonte, "perguntas": faq},
        "paginas": registros,
    }


# --------------------------------------------------------------------------
# Validador
# --------------------------------------------------------------------------

_TRAVESSAO = re.compile(r"[—–]|\s-\s")
_CONTRASTE = re.compile(r"\bnão (é|são)\b[^.;]{0,80}?,\s*(é|são)\b|\bnão\b[^.;]{0,60}?[,—–]\s*é\b", re.I)
# cita preco: valor em moeda, gratuidade, plano ou "a partir de". Falar de
# teste de preco como metodologia (Simulator) continua permitido.
_PRECO = re.compile(r"R\$|US\$|\$\s?\d|€\s?\d|\bgr[aá]tis\b|\bgratuit|\bfree\b|\ba partir de\b|\bplano (b[aá]sico|pro)\b|"
                    r"\bpor m[eê]s\b|\bmensalidade\b|\bassinatura\b", re.I)


def validar(doc: dict, corrida: Corrida, schema: dict | None = None) -> dict:
    from jsonschema import Draft202012Validator

    viol, avisos = [], []

    def v(regra, caminho, detalhe=""):
        viol.append({"regra": regra, "caminho": caminho, "detalhe": str(detalhe)[:160]})

    schema = schema or carregar_schema(corrida.cfg)
    for e in Draft202012Validator(schema).iter_errors(doc):
        v("schema", "/" + "/".join(str(x) for x in e.path), e.message)
    if viol:
        return {"violacoes": viol, "avisos": avisos}
    for i, r in enumerate(doc["paginas"]):
        cam = f"paginas[{i}]({r['url']})"
        if r["estado"] != "ok":
            continue
        pag = corrida.paginas.obter(r["url"])
        if pag is None or not pag.ok:
            v("pagina_nao_guardada", cam)
            continue
        val = pag.texto_validacao()
        t = r["trecho_definidor"]["valor"]
        if t:
            if len(t.split()) > MAX_PALAVRAS_TRECHO:
                v("trecho_longo", cam, t)
            if not citacao_confere(t, val):
                v("trecho_nao_literal", cam, t)
            if canonica(r["trecho_definidor"]["url"]) != canonica(r["url"]):
                v("trecho_sem_url", cam)
        else:
            avisos.append(f"{r['url']}: sem trecho definidor")
        for q in r["perguntas_respondidas"]:
            if not citacao_confere(q, val):
                v("pergunta_nao_literal", cam, q)
    return {"violacoes": viol, "avisos": avisos}


def validar_pautas(cfg: dict, proibidos: list[str] | None = None) -> list[dict]:
    """Texto nosso do bloco consolidado: titulo afirmativo, sem travessao,
    sem 'não X, é Y', sem concorrente, empresa de pesquisa, cliente ou preco."""
    viol = []
    nomes = nomes_concorrentes(cfg) + (proibidos or [])
    extras = ["Ipsos", "Kantar", "NielsenIQ", "Nielsen", "Dynata", "GreenBook", "Bain", "PwC", "Toluna", "Zappi"]
    rx_nomes = [(n, re.compile(r"\b" + re.escape(n) + r"\b", re.I)) for n in set(nomes + extras)]
    for slug, bloco in cfg.get("consolidado", {}).items():
        textos = [("titulo", bloco.get("titulo", "")), ("leitura", bloco.get("leitura", ""))]
        for j, pa in enumerate(bloco.get("pautas", [])):
            for campo in ("pergunta_faq", "artigo", "post", "video"):
                textos.append((f"pautas[{j}].{campo}", pa.get(campo, "")))
        if bloco.get("titulo", "").strip().endswith("?"):
            viol.append({"regra": "titulo_nao_afirmativo", "caminho": slug, "detalhe": bloco["titulo"]})
        if len(bloco.get("pautas", [])) > 5:
            viol.append({"regra": "pautas_demais", "caminho": slug, "detalhe": str(len(bloco["pautas"]))})
        for campo, t in textos:
            if _TRAVESSAO.search(t):
                viol.append({"regra": "travessao", "caminho": f"{slug}.{campo}", "detalhe": t[:120]})
            if _CONTRASTE.search(t):
                viol.append({"regra": "nao_x_e_y", "caminho": f"{slug}.{campo}", "detalhe": t[:120]})
            if campo.startswith("pautas"):
                if _PRECO.search(t):
                    viol.append({"regra": "preco", "caminho": f"{slug}.{campo}", "detalhe": t[:120]})
                for n, rx in rx_nomes:
                    if rx.search(t):
                        viol.append({"regra": "nome_de_empresa", "caminho": f"{slug}.{campo}", "detalhe": n})
                if re.search(r"\b(qualilab|dash lab|video lab|diary lab|community lab|synthetic lab|survey qa|"
                             r"survey studio|shopper insight lab|review pulse|deskor|simulator|shelf-lab|shadow ai)\b",
                             t, re.I) and campo.endswith("pergunta_faq"):
                    viol.append({"regra": "pauta_parte_do_produto", "caminho": f"{slug}.{campo}", "detalhe": t[:120]})
    return viol


# --------------------------------------------------------------------------
# Consolidado
# --------------------------------------------------------------------------

def _contar_paginas(regs: list[dict], campo: str) -> Counter:
    c = Counter()
    for r in regs:
        for x in set(r[campo]):
            c[x] += 1
    return c


def _termos_mais_usados(regs: list[dict], cat: dict) -> list[tuple[str, int]]:
    c = Counter()
    for r in regs:
        pag_txt = " ".join([r["termo_categoria"], r["titulo"], r["trecho_definidor"]["valor"],
                            " ".join(r["atributos_prometidos"])]).lower()
        for t in cat["termos_categoria"]:
            if _rx_termo(t).search(pag_txt):
                c[t] += 1
    return c.most_common(8)


def _fmt_contagem(c: Counter | list, n: int = 8) -> str:
    itens = c.most_common(n) if isinstance(c, Counter) else c[:n]
    return ", ".join(f"{k} ({v})" for k, v in itens) if itens else "nenhum registro nas páginas lidas"


def resumo_categoria(doc: dict, cat: dict) -> dict:
    regs = [r for r in doc["paginas"] if r["estado"] == "ok"]
    lideres = {r["fornecedor"] for r in regs if r["tipo_pagina"] in ("produto", "documentação")}
    attr_forn: dict[str, set] = defaultdict(set)
    exemplos: dict[str, list] = defaultdict(list)
    for r in regs:
        for a in r["atributos_categoria"]:
            attr_forn[a].add(r["fornecedor"])
    for r in regs:
        for frase in r["atributos_prometidos"]:
            for rot, radicais in cat["atributos_lexico"].items():
                if any(re.search((r"\b" if re.match(r"\w", x) else "") + re.escape(x.lower()), frase.lower())
                       for x in radicais) and len(exemplos[rot]) < 2:
                    exemplos[rot].append((frase, r["fornecedor"]))
                    break
    return {
        "lidas": len(regs),
        "lideres": sorted(lideres),
        "termos": _termos_mais_usados(regs, cat),
        "metodologias": _contar_paginas(regs, "metodologias"),
        "tipos": _contar_paginas(regs, "tipos_de_projeto"),
        "verticais": _contar_paginas(regs, "verticais"),
        "atributos": sorted(((k, len(v)) for k, v in attr_forn.items()), key=lambda kv: (-kv[1], kv[0])),
        "exemplos": exemplos,
        "formatos": _contar_paginas(regs, "formato"),
        "tipos_pagina": Counter(r["tipo_pagina"] for r in regs),
        # frase com verbo vem antes de titulo de pagina ("Marca | Slogan")
        "trechos": sorted(((r["trecho_definidor"]["valor"], r["url"], r["fornecedor"]) for r in regs
                           if r["trecho_definidor"]["valor"]),
                          key=lambda t: ("|" in t[0], not _DEFINE.search(t[0]), -len(t[0].split()))),
    }


def secao_markdown(slug: str, doc: dict, cfg: dict, curado: dict) -> str:
    cat = cfg["categorias"][slug]
    res = resumo_categoria(doc, cat)
    lac = lacunas_de_faq(doc["paginas"], doc["faq_cassiai"]["perguntas"], cat)
    titulo = curado.get("titulo") or f"{cat['nome']}: {res['lidas']} páginas lidas"
    L = [f"## {titulo}", "",
         f"**{cat['nome']}** · {cat['categoria_pt']}. {res['lidas']} de {doc['meta']['paginas_planejadas']} páginas lidas. "
         f"Palavras do cliente: {', '.join(cat['palavras_do_cliente'])}.", ""]
    if curado.get("leitura"):
        L += [curado["leitura"], ""]
    L += ["**Termos de categoria mais usados** (páginas que usam o termo no título, na definição ou nos atributos): "
          + _fmt_contagem(res["termos"]), ""]
    L += ["**Metodologias:** " + _fmt_contagem(res["metodologias"]),
          "",
          "**Tipos de projeto:** " + _fmt_contagem(res["tipos"]),
          "",
          "**Verticais:** " + _fmt_contagem(res["verticais"]), ""]
    L += ["**Atributos que se repetem entre os líderes** (fornecedores que prometem):", ""]
    for rot, n in res["atributos"][:8]:
        ex = res["exemplos"].get(rot)
        exemplo = f" Exemplo: \"{ex[0][0]}\" ({ex[0][1]})." if ex else ""
        L.append(f"- {rot}: {n}.{exemplo}")
    L += ["", "**Como os líderes definem a categoria** (trecho literal):", ""]
    for t, u, f in res["trechos"][:3]:
        L.append(f"- \"{t}\" ({f}, {u})")
    faq_n = len(doc["faq_cassiai"]["perguntas"])
    L += ["", f"**Perguntas que os líderes respondem e a CassiAI não responde** (comparadas com as {faq_n} perguntas "
          f"do FAQ atual em `{Path(doc['faq_cassiai']['fonte']).name if doc['faq_cassiai']['fonte'].endswith('.py') else doc['faq_cassiai']['fonte']}`):", ""]
    if lac:
        for g in lac[:10]:
            L.append(f"- \"{g['pergunta']}\" ({', '.join(g['fontes'])})")
    else:
        L.append("- Nenhuma pergunta literal de FAQ nas páginas lidas que o FAQ atual deixe de cobrir.")
    L += ["", "**Formatos que funcionam:** " + _fmt_contagem(res["formatos"])
          + ". Tipos de página lidos: " + _fmt_contagem(res["tipos_pagina"]) + ".", ""]
    pautas = curado.get("pautas", [])
    if pautas:
        L += ["**Pautas**", ""]
        for i, pa in enumerate(pautas, 1):
            L += [f"{i}. **FAQ:** {pa['pergunta_faq']}",
                  f"   - Artigo: {pa['artigo']}",
                  f"   - Post: {pa['post']}",
                  f"   - Vídeo: {pa['video']}"]
        L.append("")
    if doc["meta"]["bloqueados"]:
        L += ["<sub>Sem leitura: " + "; ".join(doc["meta"]["bloqueados"]) + "</sub>", ""]
    return "\n".join(L)


def consolidado_markdown(docs: dict[str, dict], cfg: dict, corrida: Corrida | None = None) -> str:
    curado = cfg.get("consolidado", {})
    abertura = curado.get("_abertura", {})
    total = sum(d["meta"]["paginas_lidas"] for d in docs.values())
    plan = sum(d["meta"]["paginas_planejadas"] for d in docs.values())
    L = [f"# {abertura.get('titulo', 'Conteúdo por categoria')}", "",
         f"Base: {total} páginas lidas de {plan} planejadas, em {len(docs)} categorias, coletadas em {HOJE} pelo "
         f"scraper-lab (vertical `conteudo_categoria`), com robots.txt respeitado, uma requisição por vez por domínio "
         f"e cache em disco. Páginas: home e produto dos fornecedores mais citados no painel GEO de 25 a 29/11, fontes "
         f"de terceiros que os assistentes usaram e comparativos achados por busca. Arquivo interno: os nomes de "
         f"concorrentes ficam aqui. As pautas valem para texto público e não nomeiam ninguém.", ""]
    for paragrafo in abertura.get("paragrafos", []):
        L += [paragrafo, ""]
    for slug in cfg["categorias"]:
        if slug in docs:
            L.append(secao_markdown(slug, docs[slug], cfg, curado.get(slug, {})))
    L += ["## Método e limites", "",
          f"Extração: {docs[next(iter(docs))]['meta']['motor'] if docs else ''}. Perguntas e trechos são literais e "
          f"foram conferidos de novo contra o texto guardado de cada página. Metodologias, tipos de projeto, verticais "
          f"e atributos saem de léxico por categoria (palavra inteira ou radical), contados por página ou por "
          f"fornecedor. A lacuna de FAQ compara as palavras de cada pergunta dos líderes com a pergunta mais próxima "
          f"do FAQ atual; abaixo de 50% de cobertura, entra como lacuna. G2 e Capterra respondem 403 a acesso direto e "
          f"ficaram fora. Cada número entre parênteses é a quantidade de páginas, ou de fornecedores no caso dos "
          f"atributos.", ""]
    return "\n".join(L)


def gravar_saida(corrida: Corrida, slug: str, doc: dict) -> Path:
    gravar_json(corrida.arquivo(slug), doc, indent=2)
    return corrida.arquivo(slug)


def ler_docs(corrida: Corrida) -> dict[str, dict]:
    return {s: ler_json(corrida.arquivo(s), None) for s in corrida.cfg["categorias"]
            if corrida.arquivo(s).is_file()}
