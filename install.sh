#!/usr/bin/env bash
# development-skills を ~/.claude へソフトリンクで導入するインストーラ
#
# 使い方:
#   ./install.sh          # 既存の同名エントリはスキップ（安全側）
#   ./install.sh --force  # 既存エントリを削除してこのリポジトリへのリンクに置き換え（注意: 既存実体は消える）
#
# 方式: ディレクトリ丸ごとではなく「中身1つずつ」をリンクする。
#   例) ~/.claude/skills/memory -> <このリポジトリ>/skills/memory
# こうすることで、導入先に元からあるローカル専用スキル・hooks と共存できる。
# リポジトリを git pull すればリンク先の実体が更新されるので、全現場に即反映される。
#
# settings.json は自動編集しない。hooks の配線は README の「hooks の配線」を見て
# 手動で足すこと（既存の settings を壊さないため）。

set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DST="$HOME/.claude"
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

link_children() {
	local from="$1" to="$2"
	mkdir -p "$to"
	local entry name target
	for entry in "$from"/*; do
		[ -e "$entry" ] || continue
		name="$(basename "$entry")"
		target="$to/$name"
		if [ -L "$target" ] && [ "$(readlink "$target")" = "$entry" ]; then
			echo "    = $name（リンク済み）"
		elif [ -e "$target" ] || [ -L "$target" ]; then
			if [ "$FORCE" = 1 ]; then
				rm -rf "$target"
				ln -s "$entry" "$target"
				echo "    ! $name（既存を削除してリンクに置換）"
			else
				echo "    - $name（既存ありスキップ。リンクへの置換は --force）"
			fi
		else
			ln -s "$entry" "$target"
			echo "    + $name"
		fi
	done
}

echo "==> 導入先: $DST（モード: $([ "$FORCE" = 1 ] && echo '--force 置換' || echo '既存スキップ')）"

for dir in skills hooks; do
	echo "  $dir/"
	link_children "$SRC/$dir" "$DST/$dir"
done

echo ""
echo "==> 残りの手動ステップ:"
echo "    1. hooks の配線を ~/.claude/settings.json に足す（README「hooks の配線」参照）"
echo "    2. 前提 CLI の確認: codex / uv / node（README「前提ツール」参照）"
echo ""
echo "==> アンインストール: このリポジトリを指すリンクだけを外すには"
echo "    find ~/.claude -maxdepth 3 -type l -lname \"$SRC/*\" -delete"
