#!/usr/bin/env python3
"""Graphviz の DOT から、HTML に埋め込める SVG を作る。

使い方:
  python3 render_diagrams.py diagram.dot                  # 同じフォルダに diagram.svg を書く
  python3 render_diagrams.py diagrams/ --out build/diagrams
  python3 render_diagrams.py diagrams/ --out build/diagrams --figure-html build/figures.html

後処理:
  1. dot -Tsvg の出力から XML 宣言・DOCTYPE・コメントを除き、<svg から後ろだけを使う
  2. SVG の中の id（と、それを指す href="#..." / url(#...)）に、ファイル名を接頭辞として付ける
  3. <svg> に role="img" と、図の題名の aria-label を付ける

図の題名は、DOT の先頭行の「// title: 題名」から取る。なければファイル名を使う。
--figure-html を付けると、各図を <figure class="diagram"> に包み、拡大用の <dialog> と
スクリプトを添えた HTML の断片を書く。見た目は assets/diagram.css を読み込む。

Python 3.9 以上、標準ライブラリのみ。Graphviz の dot が PATH にあること。
"""
from __future__ import annotations

import argparse
import html
import re
import shutil
import subprocess
import sys
from pathlib import Path

TITLE_RE = re.compile(r"^\s*//\s*title:\s*(.+?)\s*$")
STEM_RE = re.compile(r"[A-Za-z0-9_-]+")

ZOOM_DIALOG = """<dialog id="zoom" aria-label="図の拡大">
  <button type="button" class="close" onclick="this.closest('dialog').close()">閉じる</button>
  <div class="zoom-content" id="zoom-content"></div>
</dialog>
<script>
function openDiagram(i) {
  const wraps = document.querySelectorAll('.diagram .svg-wrap');
  const content = document.getElementById('zoom-content');
  content.innerHTML = wraps[i].innerHTML;
  // 写しの id が本体の図とぶつからないよう、写しからは id を外す
  content.querySelectorAll('[id]').forEach(function (el) { el.removeAttribute('id'); });
  document.getElementById('zoom').showModal();
}
document.getElementById('zoom').addEventListener('click', function (e) {
  if (e.target === this) this.close();
});
</script>
"""


def read_title(source: Path) -> str:
    """DOT の先頭行の「// title: ...」を返す。なければファイル名。"""
    with source.open(encoding="utf-8") as f:
        first = f.readline()
    match = TITLE_RE.match(first)
    return match.group(1) if match else source.stem


def run_dot(dot: str, source: Path) -> str:
    result = subprocess.run(
        [dot, "-Tsvg", str(source)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    if result.returncode:
        raise RuntimeError(f"dot が失敗しました（{source}）:\n{result.stderr}")
    if result.stderr.strip():
        # 警告（フォントが見つからないなど）は止めずに表示する
        print(f"[dot の警告] {source}:\n{result.stderr.strip()}", file=sys.stderr)
    return result.stdout


def postprocess(svg: str, stem: str, title: str) -> str:
    start = svg.find("<svg")
    if start < 0:
        raise ValueError(f"dot の出力に <svg がありません（{stem}）")
    svg = svg[start:]
    # 1つの HTML に複数の図を埋め込んでも id がぶつからないよう、図ごとに接頭辞を付ける
    svg = re.sub(r'\bid="([^"]+)"', lambda m: f'id="{stem}-{m.group(1)}"', svg)
    svg = re.sub(r'href="#([^"]+)"', lambda m: f'href="#{stem}-{m.group(1)}"', svg)
    svg = re.sub(r"url\(#([^)]+)\)", lambda m: f"url(#{stem}-{m.group(1)})", svg)
    return svg.replace(
        "<svg ",
        '<svg role="img" aria-label="' + html.escape(title, quote=True) + '" ',
        1,
    )


def figure(index: int, title: str, svg: str) -> str:
    return (
        '<figure class="diagram">\n'
        f'  <figcaption><span>図{index + 1}</span>{html.escape(title)}</figcaption>\n'
        f'  <div class="svg-wrap">{svg}</div>\n'
        '  <div class="figure-tools">\n'
        f'    <button type="button" onclick="openDiagram({index})">拡大</button>\n'
        '  </div>\n'
        '</figure>\n'
    )


def collect(inputs: list[Path]) -> list[Path]:
    sources: list[Path] = []
    for item in inputs:
        if item.is_dir():
            sources.extend(sorted(item.glob("*.dot")))
        elif item.suffix == ".dot":
            sources.append(item)
        else:
            raise ValueError(f".dot ファイルかフォルダを渡してください: {item}")
    if not sources:
        raise ValueError("DOT ファイルが見つかりません")
    return sources


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("inputs", nargs="+", type=Path, help=".dot ファイル、または .dot を含むフォルダ")
    parser.add_argument("--out", type=Path, help="SVG の出力先フォルダ（省略時は DOT と同じフォルダ）")
    parser.add_argument("--figure-html", type=Path, help="<figure> と拡大用の <dialog> を並べた HTML の断片の出力先")
    parser.add_argument("--dot", default="dot", help="Graphviz の dot コマンド")
    args = parser.parse_args()

    dot = shutil.which(args.dot)
    if not dot:
        parser.error("Graphviz の dot が見つかりません。Graphviz を入れるか --dot で指定してください。")

    figures: list[str] = []
    for index, source in enumerate(collect(args.inputs)):
        stem = source.stem
        if not STEM_RE.fullmatch(stem):
            raise ValueError(f"ファイル名は英数字・_・- だけにしてください（id の接頭辞に使うため）: {source.name}")
        title = read_title(source)
        svg = postprocess(run_dot(dot, source), stem, title)
        out_dir = args.out or source.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"{stem}.svg"
        target.write_text(svg, encoding="utf-8")
        print(f"{source} -> {target}（{title}）")
        figures.append(figure(index, title, svg))

    if args.figure_html:
        args.figure_html.parent.mkdir(parents=True, exist_ok=True)
        args.figure_html.write_text("".join(figures) + ZOOM_DIALOG, encoding="utf-8")
        print(f"HTML の断片: {args.figure_html}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"失敗しました: {exc}", file=sys.stderr)
        raise SystemExit(1)
