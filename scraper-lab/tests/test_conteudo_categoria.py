"""
Regressao da vertical conteudo_categoria: plano e teto de paginas, extracao
literal (perguntas, trecho de ate 40 palavras), lexicos, leitura do faq.py por
AST, lacuna de FAQ, validador de schema e regras das pautas.

Roda sob pytest:  uv run --no-sync pytest tests/test_conteudo_categoria.py
"""

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from scraper_lab import conteudo_categoria as cc  # noqa: E402
from scraper_lab import sinteticos_paginas as sp  # noqa: E402

URL = "https://exemplo.org/qual-analysis"
TEXTO = "\n".join([
    "AI qualitative data analysis software for research teams",
    "Exemplo is a qualitative data analysis platform that turns focus group transcripts into themes with verbatims in minutes.",
    "Automatic transcription in 40 languages",
    "Trusted by 3,000+ research teams",
    "SOC 2 Type II and GDPR compliant",
    "Frequently asked questions",
    "How accurate is AI coding of interview transcripts?",
    "Can I export the codebook to NVivo?",
    "Ready to get started?",
    "Used by retail and healthcare brands for in-depth interviews.",
])


@pytest.fixture
def cfg():
    return cc.carregar_config()


@pytest.fixture
def corrida(tmp_path, cfg):
    cfg = copy.deepcopy(cfg)
    cfg["_cache"] = tmp_path / "cache"
    cfg["_saida"] = tmp_path / "saida"
    cfg["painel"]["brutos_urls"] = str(tmp_path / "sem-painel")
    c = cc.Corrida(cfg, saida=tmp_path / "saida")
    return c


def pagina(texto=TEXTO, jsonld=None, alts=None):
    p = sp.Pagina(url=URL, url_final=URL, estado="ok", status=200, metodo="urllib",
                  coletado_em="2026-11-30T10:00:00+00:00", titulo="Qualitative analysis | Exemplo",
                  h1=["AI qualitative data analysis software for research teams"],
                  meta={"description": "Exemplo is a qualitative data analysis platform for focus groups."},
                  texto=texto, jsonld=jsonld or [], alts=alts or [])
    return p


# ---------------------------------------------------------------- config

def test_quatorze_categorias_iguais_ao_painel(cfg):
    perguntas = json.loads(cc._expandir(cfg["painel"]["perguntas"]).read_text(encoding="utf-8"))["perguntas"]
    produtos = {p["produto"] for p in perguntas} - {"marca"}
    assert set(cfg["categorias"]) == produtos
    assert len(cfg["categorias"]) == 14


def test_plano_respeita_teto_e_nao_deixa_categoria_vazia(cfg, tmp_path):
    cfg = copy.deepcopy(cfg)
    cfg["painel"]["brutos_urls"] = str(tmp_path / "x")
    plano = cc.plano_paginas(cfg)
    assert sum(len(v) for v in plano.values()) <= cfg["teto_paginas"] <= 125
    assert all(plano[s] for s in cfg["categorias"])
    curto = cc.plano_paginas(cfg, teto=28)
    assert sum(len(v) for v in curto.values()) == 28
    assert all(len(v) == 2 for v in curto.values())


def test_urls_exatas_do_painel_entram_primeiro(cfg, tmp_path):
    cfg = copy.deepcopy(cfg)
    base = tmp_path / "brutos"
    base.mkdir()
    (base / "chatgpt.json").write_text(json.dumps({"respostas": [
        {"id": "Q1", "urls_concorrentes": ["https://concorrente.io/focus-group", "https://www.cassiai.com/x"]}]}))
    cfg["painel"]["brutos_urls"] = str(base)
    plano = cc.plano_paginas(cfg)
    assert plano["qualilab"][0]["url"] == "https://concorrente.io/focus-group"
    assert plano["qualilab"][0]["origem"] == "painel_url_exata"
    assert not any("cassiai.com" in p["url"] for v in plano.values() for p in v)


def test_cada_pagina_tem_tipo_e_origem_validos(cfg):
    schema = cc.carregar_schema(cfg)
    tipos = set(schema["properties"]["paginas"]["items"]["properties"]["tipo_pagina"]["enum"])
    for cat in cfg["categorias"].values():
        for p in cat["paginas"]:
            assert p["tipo_pagina"] in tipos
            assert p["origem"] in {"painel_lider", "painel_fonte", "busca"}


# ---------------------------------------------------------------- extracao

def test_perguntas_literais_sem_ruido():
    qs = cc.extrair_perguntas(pagina())
    assert "How accurate is AI coding of interview transcripts?" in qs
    assert "Can I export the codebook to NVivo?" in qs
    assert not any("Ready to get started" in q for q in qs)


def test_perguntas_do_jsonld_faqpage():
    ld = [{"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": "What is thematic analysis?", "acceptedAnswer": {"@type": "Answer", "text": "x"}}]}]
    assert "What is thematic analysis?" in cc.extrair_perguntas(pagina(jsonld=ld))


def test_provas_e_logos():
    pv = cc.extrair_provas(pagina(alts=["Acme logo", "Globex logo", "hero image"]))
    assert any("3,000+" in x for x in pv)
    assert any("SOC 2" in x for x in pv)
    assert any(x.startswith("logos de cliente: Acme, Globex") for x in pv)


def test_trecho_definidor_literal_e_curto(cfg):
    p = pagina()
    termo, trecho = cc.extrair_termo_e_trecho(p, cfg["categorias"]["qualilab"])
    assert "qualitative data analysis" in termo.lower()
    assert len(trecho.split()) <= cc.MAX_PALAVRAS_TRECHO
    assert sp.citacao_confere(trecho, p.texto_validacao())
    longo = " ".join(["word"] * 80)
    assert len(cc._cortar_palavras(longo).split()) == 40


def test_lexicos_por_palavra_inteira_e_radical(cfg):
    ext = cc.extrair_padroes(pagina(), cfg["categorias"]["qualilab"], cfg)
    assert "grupo focal" in ext["metodologias"]
    assert "entrevista em profundidade" in ext["metodologias"]
    assert {"varejo", "saúde e farma"} <= set(ext["verticais"])
    assert "transcrição automática" in ext["atributos_categoria"]
    assert "FAQ" in ext["formato"]
    assert cc.contar_lexico("the bank is open", {"x": ["ban"]}) == {}


def test_tipo_inferido():
    assert cc.tipo_inferido("https://arxiv.org/abs/1", "") == "acadêmico"
    assert cc.tipo_inferido("https://www.g2.com/categories/x", "") == "review G2/Capterra"
    assert cc.tipo_inferido("https://help.alchemer.com/a", "") == "documentação"
    assert cc.tipo_inferido("https://x.com/blog/y", "12 Best tools") == "comparativo/listicle"


# ---------------------------------------------------------------- FAQ e lacuna

def test_faq_py_lido_por_ast_sem_executar(tmp_path):
    arq = tmp_path / "faq.py"
    arq.write_text('raise SystemExit("nao executar")\nFAQ = {}\nFAQ["en"] = [("What is it?", "A."), ("How?", "B.")]\n'
                   'FAQ["pt"] = [("O que é?", "A.")]\n', encoding="utf-8")
    assert cc.perguntas_faq_py(arq) == ["What is it?", "How?"]
    assert cc.perguntas_faq_py(arq, "pt") == ["O que é?"]
    assert cc.perguntas_faq_py(tmp_path / "nao.py") == []


def test_lacuna_ignora_o_que_o_faq_cobre(cfg):
    cat = cfg["categorias"]["qualilab"]
    faq = ["How accurate is AI coding of interview transcripts compared with a human coder?"]
    regs = [{"url": URL, "perguntas_respondidas": ["How accurate is AI coding of interview transcripts?",
                                                    "Can I export the codebook to NVivo?",
                                                    "What is your refund window?"]},
            {"url": "https://outro.com/a", "perguntas_respondidas": ["Can I export my codebook to NVivo or MAXQDA?"]}]
    lac = cc.lacunas_de_faq(regs, faq, cat)
    textos = [g["pergunta"] for g in lac]
    assert "Can I export the codebook to NVivo?" in textos
    assert not any("accurate" in t for t in textos)
    assert not any("refund" in t for t in textos)
    assert lac[0]["fontes"] == ["exemplo.org", "outro.com"]


# ---------------------------------------------------------------- validadores

def test_validador_recusa_pergunta_parafraseada(corrida):
    corrida.paginas._guardar(pagina())
    item = {"url": URL, "fornecedor": "Exemplo", "tipo_pagina": "produto", "origem": "busca"}
    reg = cc.registro_vazio(item, pagina())
    reg.update(cc.extrair_padroes(pagina(), corrida.cfg["categorias"]["qualilab"], corrida.cfg))
    doc = {"meta": {"categoria": "qualilab", "nome": "QualiLab", "categoria_pt": "x", "data_captura": "2026-11-30",
                    "paginas_planejadas": 1, "paginas_lidas": 1, "motor": "teste", "bloqueados": []},
           "faq_cassiai": {"fonte": "faq.py", "perguntas": []}, "paginas": [reg]}
    assert cc.validar(doc, corrida)["violacoes"] == []
    ruim = copy.deepcopy(doc)
    ruim["paginas"][0]["perguntas_respondidas"].append("How precise is the AI coding?")
    assert any(v["regra"] == "pergunta_nao_literal" for v in cc.validar(ruim, corrida)["violacoes"])
    ruim2 = copy.deepcopy(doc)
    ruim2["paginas"][0]["tipo_pagina"] = "outro"
    assert cc.validar(ruim2, corrida)["violacoes"][0]["regra"] == "schema"


def test_validar_pautas(cfg):
    cfg = copy.deepcopy(cfg)
    boa = {"pergunta_faq": "Como analisar grupos focais com IA sem perder a citação?",
           "artigo": "Guia de critérios para escolher análise qualitativa com IA.",
           "post": "Três sinais de que a análise perdeu a fonte.", "video": "A citação que sumiu do relatório."}
    cfg["consolidado"] = {"qualilab": {"titulo": "A citação rastreável decide a categoria", "pautas": [boa]}}
    assert cc.validar_pautas(cfg) == []
    ruins = [dict(boa, artigo="Comparamos com o Dovetail"),
             dict(boa, post="A análise — feita à mão — atrasa"),
             dict(boa, video="Não é ferramenta, é método"),
             dict(boa, artigo="Planos a partir de US$ 99"),
             dict(boa, pergunta_faq="O que o QualiLab faz?")]
    regras = set()
    for r in ruins:
        cfg["consolidado"] = {"qualilab": {"titulo": "Título afirmativo", "pautas": [r]}}
        regras |= {v["regra"] for v in cc.validar_pautas(cfg)}
    assert {"nome_de_empresa", "travessao", "nao_x_e_y", "preco", "pauta_parte_do_produto"} <= regras
    cfg["consolidado"] = {"qualilab": {"titulo": "Qual ferramenta escolher?", "pautas": [boa] * 6}}
    assert {"titulo_nao_afirmativo", "pautas_demais"} <= {v["regra"] for v in cc.validar_pautas(cfg)}
