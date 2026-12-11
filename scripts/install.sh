#!/usr/bin/env bash
set -euo pipefail
umask 077

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
case "$(uname -s)" in
    Linux) default_install="${XDG_DATA_HOME:-$HOME/.local/share}/gemini-connect" ;;
    Darwin) default_install="$HOME/Library/Application Support/Gemini Connect/install" ;;
    *) echo "Gemini Connect supports Linux and macOS." >&2; exit 1 ;;
esac

destination=${GEMINI_CONNECT_INSTALL_DIR:-$default_install}
bin_dir=${GEMINI_CONNECT_BIN_DIR:-$HOME/.local/bin}
venv="$destination/venv"
install_godot=false
install_web=false
install_desktop=false
host_args=(install-host)
while (($# > 0)); do
    case "$1" in
        --godot) install_godot=true; shift ;;
        --web) install_web=true; shift ;;
        --desktop) install_desktop=true; shift ;;
        --chrome-id)
            if (($# < 2)); then echo "--chrome-id requires an ID." >&2; exit 1; fi
            host_args+=("$1" "$2")
            shift 2 ;;
        --help)
            printf 'Usage: bash scripts/install.sh [--desktop] [--godot] [--web] [--chrome-id EXTENSION_ID]\n'
            exit ;;
        *) echo "Unknown argument: $1" >&2; exit 1 ;;
    esac
done

python=${PYTHON:-python3}
"$python" -c 'import sys; sys.exit("Python 3.11 or later is required.") if sys.version_info < (3, 11) else None'
mkdir -p -- "$destination" "$bin_dir"
backend_spec="$repo/backend"
if $install_desktop; then
    backend_spec="$repo/backend[desktop]"
fi
packages=("$backend_spec")
if $install_godot; then
    packages+=("$repo/plugins/godot")
fi
if $install_web; then
    packages+=("$repo/plugins/web")
fi
if command -v uv >/dev/null 2>&1; then
    if [[ ! -x "$venv/bin/python" ]]; then
        uv venv --python "$python" "$venv"
    fi
    uv pip install --python "$venv/bin/python" "${packages[@]}"
else
    if [[ ! -x "$venv/bin/python" ]]; then
        "$python" -m venv "$venv"
    fi
    "$venv/bin/python" -m pip install "${packages[@]}"
fi

if $install_web && [[ -z "${GEMINI_CONNECT_WEB_BROWSER_BIN:-}" ]]; then
    "$venv/bin/python" -m playwright install chromium --only-shell
fi

# 与 scripts/install.ps1 -Desktop 对齐：将完整的只读前端源码树与内置 Skill 同步进安装目录，
# 使 `gemini-connect desktop` 无需 GEMINI_CONNECT_UI_DIR 也能找到 UI。
# 静态资源写入跨普通重装存活的 <state>/install/ui_assets（resolve_ui_dir 已支持该候选），
# 而不是 site-packages：普通重装会抹掉包目录里的文件。
# 整个 extension/src 目录整体复制，避免维护文件白名单造成模块图缺失（例如 i18n.js、locales/）导致桌面白屏。
# 参数：$1=仓库根目录，$2=虚拟环境 Python。
sync_desktop_assets() {
    local repo_root=$1 venv_python=$2
    local pkg_root ui_dest src skill_src skill_dest
    pkg_root=$("$venv_python" -c 'import gemini_connect, pathlib; print(pathlib.Path(gemini_connect.__file__).parent)')
    ui_dest=$("$venv_python" -c 'from gemini_connect.settings import state_dir; print(state_dir() / "install" / "ui_assets")')
    mkdir -p -- "$ui_dest"
    src="$repo_root/extension/src"
    if [[ ! -d "$src" ]]; then
        echo "Missing desktop UI source directory: $src" >&2
        return 1
    fi
    cp -R "$src/." "$ui_dest/"
    # 清理旧版安装器写入 site-packages 的静态资源，避免残缺副本遮蔽持久化目录。
    rm -rf -- "$pkg_root/ui_assets"
    skill_src="$repo_root/skills/gemini-connect-local-code"
    if [[ -d "$skill_src" ]]; then
        skill_dest="$pkg_root/skills/gemini-connect-local-code"
        mkdir -p -- "$skill_dest"
        cp -R "$skill_src/." "$skill_dest/"
    fi
}

if $install_desktop; then
    sync_desktop_assets "$repo" "$venv/bin/python"
    if [[ "$(uname -s)" == "Darwin" ]]; then
        desktop_app=$("$venv/bin/python" -c 'from gemini_connect.macos_app import ensure_app; print(ensure_app())')
        printf 'Desktop app: %s\n' "$desktop_app"
    fi
fi

command_path="$bin_dir/gemini-connect"
if [[ -e "$command_path" || -L "$command_path" ]]; then
    if [[ "$(readlink "$command_path" || true)" != "$venv/bin/gemini-connect" ]]; then
        echo "Another command already exists at $command_path." >&2
        exit 1
    fi
else
    ln -s -- "$venv/bin/gemini-connect" "$command_path"
fi
"$command_path" init
"$command_path" "${host_args[@]}"
printf 'Installed %s\n' "$command_path"
if [[ ":$PATH:" != *":$bin_dir:"* ]]; then
    printf 'Add %s to your PATH to call gemini-connect by name.\n' "$bin_dir"
fi
if ! command -v cloudflared >/dev/null 2>&1; then
    echo "Install cloudflared separately to use gemini-connect tunnel."
fi
