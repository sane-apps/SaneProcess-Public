#!/bin/bash
# Project-only setup. Compatible with Bash 3.2. Never source files from the target.
set -eu
unset CDPATH
export LC_ALL=C
fail() { printf 'SaneProcess: %s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'HELP'
Install from a trusted SaneProcess checkout into an existing project.
  scripts/init.sh [--target DIR] [--client NAME] [--dry-run | --check]

  generic   AGENTS.md only
  codex     AGENTS.md and a skill in .agents/skills
  grok      Codex files plus the same project skill in .grok/skills
  cursor    Same files as codex
  claude    AGENTS.md, CLAUDE.md, a Claude skill and a local Ruby guard
  all       All three skill locations and the Claude setup (default)

DIR defaults to the current directory. You can also use --generic, --codex,
--grok, --cursor, --claude, --all or --interactive. Preview with --dry-run.
--check only reads files. Custom files and settings are never overwritten.
HELP
}

client=all
action=install
target=.
interactive=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --target|--client)
            [ "$#" -ge 2 ] && [ -n "$2" ] || fail "$1 needs a value"
            case "$1" in --target) target=$2 ;; --client) client=$2 ;; esac
            shift ;;
        --all|--generic|--claude|--codex|--grok|--cursor) client=${1#--} ;;
        --interactive) interactive=1 ;;
        --dry-run|--check)
            [ "$action" = install ] || fail "choose --dry-run or --check"
            action=${1#--} ;;
        --force) fail "in-place overwrites are disabled. Use --check and review differences before upgrading." ;;
        -h|--help) usage; exit 0 ;;
        *) fail "unknown option: $1. See --help." ;;
    esac
    shift
done
if [ "$interactive" = 1 ]; then
    printf '%s\n' '1) all   2) claude   3) codex   4) grok   5) generic   6) cursor'
    printf 'Choose setup [1]: '
    IFS= read -r choice || fail "no selection"
    case "${choice:-1}" in
        1) client=all ;; 2) client=claude ;; 3) client=codex ;;
        4) client=grok ;; 5) client=generic ;; 6) client=cursor ;;
        *) client=$choice ;;
    esac
fi
case "$client" in
    all|generic|codex|grok|cursor|claude) ;;
    *) fail "unknown client: $client. See --help." ;;
esac

script=${BASH_SOURCE[0]}
case "$script" in */*) here=${script%/*} ;; *) here=. ;; esac
root=$(cd -P -- "$here/.." && pwd -P) || fail "cannot locate the checkout"
while [[ $target != / && $target == */ ]]; do target=${target%/}; done
[ ! -L "$target" ] || fail "choose the actual project directory, not a symbolic link"
[ "$target" != - ] || fail "choose a project path with --target DIR"
cd -P -- "$target" || fail "select an existing project with --target DIR"
[ "$PWD" != / ] && [ "$PWD" != "$root" ] || fail "choose a separate project with --target DIR"
# A project install in HOME would silently turn into a user-wide configuration.
# Compare device and inode so aliases and physical paths have the same outcome.
[ -n "${HOME:-}" ] || fail "set HOME before installing into a project"
for config in "$HOME" "$HOME"/.{codex,claude,grok,agents,cursor} "${CODEX_HOME:-}" "${CLAUDE_CONFIG_DIR:-}"; do
    if [[ -n $config && . -ef $config ]]; then
        fail "choose a project outside your home and client configuration roots with --target DIR"
    fi
done

# Every path below is a fixed relative name. Check ancestors as well as leaves,
# including dangling links. No directories are created until the entire plan passes.
safe_path() {
    local p=$1
    if [[ -L $p || ( -e $p && ! -f $p ) ]]; then fail "unsafe file: $p"; fi
    while [[ $p == */* ]]; do
        p=${p%/*}
        if [[ -L $p || ( -e $p && ! -d $p ) ]]; then fail "unsafe directory: $p"; fi
    done
}
count=0
issues=0
custom=0
plan() {
    local src="$root/$1" dst=$2
    [[ -f $src && ! -L $src && -s $src ]] || fail "missing or unsafe source: $1"
    safe_path "$dst"
    if [[ -f $dst ]]; then
        if cmp -s "$src" "$dst" || [[ $dst == .claude/settings.json ]]; then
            printf 'OK       %s\n' "$dst"
        elif [[ $dst == AGENTS.md || $dst == CLAUDE.md ]]; then
            if [[ -s $dst && $(wc -c < "$dst") -lt 1048576 &&
                  $'\n'$(<"$dst")$'\n' == *$'\n'"$(<"$src")"$'\n'* ]]; then
                printf 'OK       %s (merged)\n' "$dst"
            else
                printf 'KEEP     %s (custom). Review %s for instructions to merge.\n' "$dst" "$1"
                custom=$((custom + 1))
            fi
        else
            printf 'CONFLICT %s differs. Review your changes before installing.\n' "$dst" >&2
            issues=$((issues + 1))
        fi
    elif [ "$action" = check ]; then
        printf 'MISSING  %s\n' "$dst" >&2
        issues=$((issues + 1))
    else
        sources[$count]=$src
        paths[$count]=$dst
        count=$((count + 1))
        if [ "$action" = dry-run ]; then printf 'ADD      %s\n' "$dst"; fi
    fi
}

plan templates/AGENTS_TEMPLATE.md AGENTS.md
skill=skills/sane-change/SKILL.md
if [[ $client == codex || $client == grok || $client == cursor || $client == all ]]; then
    plan "$skill" ".agents/$skill"
fi
if [[ $client == grok || $client == all ]]; then
    plan "$skill" ".grok/$skill"
fi
if [[ $client == claude || $client == all ]]; then
    command -v ruby >/dev/null || fail "Claude hooks need Ruby with JSON. Use --client generic for instructions only."
    plan templates/claude-instructions.md CLAUDE.md
    plan "$skill" ".claude/$skill"
    for file in hooks/core/command_words.rb hooks/core/hook_payload.rb guard.rb; do
        plan "scripts/$file" ".claude/saneprocess/$file"
    done
    settings=.claude/settings.json
    safe_path "$settings"
    set -- "$root/templates/claude-settings.json"
    if [[ -f $settings ]]; then set -- "$@" "$PWD/$settings"; fi
    # Validate the source and parse any existing registration as data.
    (unset RUBYOPT RUBYLIB BUNDLE_GEMFILE; cd "$root" && ruby --disable-gems scripts/check_claude.rb "$@")
    # Activate last. An interrupted setup must not register an incomplete hook.
    plan templates/claude-settings.json "$settings"
fi
[ "$issues" = 0 ] || fail "$issues file(s) need attention. No files changed."
if [ "$action" = check ]; then
    [ "$custom" = 0 ] || fail "custom instructions preserved. Merge the templates to verify their contents."
    printf 'Verified %s project files.\n' "$client"
    exit 0
fi
if [ "$action" = dry-run ]; then
    printf '%s file(s) to add. No files changed.\n' "$count"
    exit 0
fi

# Publish one complete file at a time without replacing anything. A hard link
# to an exclusive staging file fails if another installer won the race.
stage=
cleanup_stage() {
    if [[ -n $stage && -f $stage && ! -L $stage ]]; then unlink "$stage"; fi
}
trap cleanup_stage EXIT
trap 'exit 1' HUP INT TERM
for ((i=0; i<count; i++)); do
    dst=${paths[$i]}
    src=${sources[$i]}
    safe_path "$dst"
    parent=.
    if [[ $dst == */* ]]; then parent=${dst%/*}; mkdir -p "$parent"; fi
    stage=$(mktemp "$parent/.saneprocess.XXXXXXXX")
    cat "$src" > "$stage"
    cmp -s "$src" "$stage" || fail "failed to stage $dst"
    safe_path "$dst"
    ln "$stage" "$dst" || fail "cannot create $dst. Review the paths above and rerun."
    cleanup_stage
    stage=
    printf 'ADDED    %s\n' "$dst"
done
printf '%s setup added %s file(s) in %s.\n' "$client" "$count" "$PWD"
if [ "$custom" != 0 ]; then
    printf 'Your existing instructions are unchanged. Review the templates above.\n'
elif [[ $client == claude || $client == all ]]; then
    printf 'Review the hook files before trusting the project in Claude Code.\n'
fi
