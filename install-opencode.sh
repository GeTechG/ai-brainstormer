#!/usr/bin/env bash
# Install the ai-brainstorm plugin skills (and the ai-review stop-gate plugin)
# for opencode.
#
# opencode discovers skills from (see https://opencode.ai/docs/skills/):
#   - ~/.config/opencode/skills/<name>/SKILL.md   (global)
#   - <project>/.opencode/skills/<name>/SKILL.md  (project)
# and plugins from the sibling plugins/ dir (https://opencode.ai/docs/plugins/).
# The stop-gate plugin is a no-op until enabled per repo with
#   python3 <skills>/ai-review/scripts/stop_gate.py --enable
#
# Usage:
#   ./install-opencode.sh                    # global (~/.config/opencode/skills)
#   ./install-opencode.sh --project <dir>    # project (<dir>/.opencode/skills)
#   ./install-opencode.sh --copy             # copy files instead of symlinking
#
# Symlinks follow repository updates. Existing real skill directories,
# including previous copies, are never overwritten.
set -euo pipefail

mode=link
dest="$HOME/.config/opencode/skills"

while [ $# -gt 0 ]; do
  case "$1" in
    --copy) mode=copy; shift ;;
    --project)
      [ $# -ge 2 ] || { echo "error: --project needs a directory" >&2; exit 2; }
      dest="$2/.opencode/skills"; shift 2 ;;
    -h|--help)
      grep '^#' "$0" | sed 's/^#\s\?\// /;s/^#\s\?//;1d' | head -n 20; exit 0 ;;
    *) echo "error: unknown option: $1" >&2; exit 2 ;;
  esac
done

src="$(cd "$(dirname "$0")/plugins/ai-brainstorm/skills" && pwd)"
plugin_src="$(cd "$src/../opencode" && pwd)/ai-review-stop-gate.js"
plugin_dest="$(dirname "$dest")/plugins"
[ -d "$src" ] || { echo "error: skills dir not found: $src" >&2; exit 1; }

mkdir -p "$dest"

for skill in ai-brainstorm ai-review; do
  target="$dest/$skill"
  if [ -e "$target" ] && [ ! -L "$target" ]; then
    echo "skip $skill: $target already exists (move it aside to reinstall)" >&2
    continue
  fi
  if [ "$mode" = link ]; then
    ln -sfn "$src/$skill" "$target"
    echo "linked  $skill -> $target"
  else
    # Never copy through a link into the checkout or an unrelated directory.
    if [ -L "$target" ]; then
      if [ ! "$target" -ef "$src/$skill" ]; then
        echo "skip $skill: unrelated symlink at $target" >&2
        continue
      fi
      unlink "$target"
    fi
    mkdir -p "$target"
    cp -R "$src/$skill/." "$target/"
    echo "copied  $skill -> $target"
  fi
done

mkdir -p "$plugin_dest"
plugin_target="$plugin_dest/ai-review-stop-gate.js"
if [ -e "$plugin_target" ] && [ ! -L "$plugin_target" ] && [ "$mode" = link ]; then
  echo "skip stop-gate plugin: real file already exists at $plugin_target (remove it or use --copy)" >&2
elif [ "$mode" = link ]; then
  ln -sfn "$plugin_src" "$plugin_target"
  echo "linked  ai-review-stop-gate.js -> $plugin_target"
else
  rm -f "$plugin_target"
  cp "$plugin_src" "$plugin_target"
  echo "copied  ai-review-stop-gate.js -> $plugin_target"
fi

echo
echo "Done. Open a new opencode session so it picks up the skills and the plugin."
echo "Check inside opencode: the skill tool should list ai-brainstorm and ai-review."
