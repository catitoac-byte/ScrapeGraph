"""
Runner da vertical conteudo_categoria (o que dizem as paginas que os
assistentes de IA citam no lugar da CassiAI, por categoria).

    uv run --no-sync python raspar_conteudo_categoria.py --plano            # paginas por categoria, sem abrir nada
    uv run --no-sync python raspar_conteudo_categoria.py --categoria qualilab
    uv run --no-sync python raspar_conteudo_categoria.py --todas
    uv run --no-sync python raspar_conteudo_categoria.py --consolidar       # so refaz o markdown a partir do JSON
    uv run --no-sync python raspar_conteudo_categoria.py --todas --copiar   # e copia o consolidado para o painel GEO

Saida: dados/saida/conteudo_categoria/<slug>.json (schema conteudo_categoria.schema.json),
_relatorio/resumo.json, _relatorio/buscas.json e _relatorio/consolidado.md.
Cache de paginas em dados/cache/conteudo_categoria/ (retomada automatica, robots.txt respeitado,
uma requisicao por vez por dominio). Termina com codigo 1 se o validador achar violacao.
"""

import argparse
import shutil
import sys
from pathlib import Path

from scraper_lab.conteudo_categoria import (
    Corrida,
    _expandir,
    carregar_config,
    carregar_schema,
    consolidado_markdown,
    gravar_saida,
    ler_docs,
    montar_categoria,
    validar,
    validar_pautas,
)
from scraper_lab.pipeline import gravar_json


def mostrar_plano(corrida: Corrida) -> None:
    print(f"teto {corrida.cfg['teto_paginas']} páginas; planejadas {corrida.total_planejado()}")
    for slug, itens in corrida.plano.items():
        print(f"\n[{slug}] {len(itens)} páginas")
        for it in itens:
            print(f"   {it['origem']:<16} {it.get('tipo_pagina') or '?':<22} {it['url']}")


def consolidar(corrida: Corrida, copiar: bool) -> int:
    docs = ler_docs(corrida)
    md = consolidado_markdown(docs, corrida.cfg, corrida)
    rel = corrida.saida / "_relatorio"
    rel.mkdir(parents=True, exist_ok=True)
    (rel / "consolidado.md").write_text(md, encoding="utf-8")
    print(f"[consolidado] {rel / 'consolidado.md'} ({len(docs)} categorias)")
    viol = validar_pautas(corrida.cfg, corrida.proibidos)
    for x in viol[:30]:
        print(f"   ! pauta {x['regra']}: {x['caminho']} {x['detalhe'][:80]}")
    if copiar:
        destino = _expandir(corrida.cfg["copia_consolidado"])
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(rel / "consolidado.md", destino)
        print(f"[cópia]       {destino}")
    return len(viol)


def rodar(corrida: Corrida, slugs: list[str]) -> int:
    schema = carregar_schema(corrida.cfg)
    resumo, total_viol = {}, 0
    for slug in slugs:
        print(f"\n=== {slug} ({len(corrida.plano[slug])} páginas) ===", flush=True)
        doc = montar_categoria(corrida, slug)
        val = validar(doc, corrida, schema)
        arq = gravar_saida(corrida, slug, doc)
        total_viol += len(val["violacoes"])
        resumo[slug] = {"lidas": doc["meta"]["paginas_lidas"], "planejadas": doc["meta"]["paginas_planejadas"],
                        "perguntas": sum(len(r["perguntas_respondidas"]) for r in doc["paginas"]),
                        "faq_cassiai": len(doc["faq_cassiai"]["perguntas"]),
                        "bloqueados": doc["meta"]["bloqueados"], "violacoes": val["violacoes"],
                        "avisos": val["avisos"]}
        print(f"    {doc['meta']['paginas_lidas']}/{doc['meta']['paginas_planejadas']} lidas, "
              f"{resumo[slug]['perguntas']} perguntas, FAQ nosso {resumo[slug]['faq_cassiai']} -> {arq}")
        print(f"    validador: {len(val['violacoes'])} violações, {len(val['avisos'])} avisos")
        for x in val["violacoes"][:10]:
            print(f"      ! {x['regra']}: {x['caminho'][:70]} {x['detalhe'][:70]}")
    rel = corrida.saida / "_relatorio"
    anterior = {}
    if (rel / "resumo.json").is_file():
        import json
        anterior = json.loads((rel / "resumo.json").read_text(encoding="utf-8")).get("categorias", {})
    anterior.update(resumo)
    gravar_json(rel / "resumo.json", {"categorias": anterior, "custo": {"chamadas_llm": corrida.llm_chamadas,
                                                                         "paginas": dict(corrida.paginas.stats)},
                                      "motor": corrida.motor}, indent=2)
    gravar_json(rel / "buscas.json", corrida.cfg.get("buscas", []), indent=2)
    print(f"\n[custo] {corrida.paginas.stats}")
    return total_viol


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--categoria", action="append", help="slug da categoria; pode repetir")
    ap.add_argument("--todas", action="store_true")
    ap.add_argument("--plano", action="store_true", help="mostra as páginas planejadas e sai")
    ap.add_argument("--consolidar", action="store_true", help="refaz só o consolidado a partir dos JSON gravados")
    ap.add_argument("--copiar", action="store_true", help="copia o consolidado para o painel GEO")
    ap.add_argument("--teto", type=int, help="teto global de páginas (padrão da vertical)")
    ap.add_argument("--saida", type=Path)
    args = ap.parse_args()

    cfg = carregar_config()
    corrida = Corrida(cfg, saida=args.saida, teto=args.teto)
    if args.plano:
        mostrar_plano(corrida)
        return
    viol = 0
    if args.todas or args.categoria:
        slugs = list(cfg["categorias"]) if args.todas else args.categoria
        desconhecidas = [s for s in slugs if s not in cfg["categorias"]]
        if desconhecidas:
            ap.error(f"categoria desconhecida: {', '.join(desconhecidas)}")
        viol += rodar(corrida, slugs)
    elif not args.consolidar:
        ap.error("informe --categoria, --todas, --consolidar ou --plano")
    viol += consolidar(corrida, args.copiar)
    sys.exit(1 if viol else 0)


if __name__ == "__main__":
    main()
