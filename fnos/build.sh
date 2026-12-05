#!/bin/sh
# 打包飞牛 fnOS 应用包（.fpk）
#
#   cd fnos && ./build.sh
#
# 依赖官方 fnpack（https://developer.fnnas.com/docs/cli/fnpack/）：
#   优先用 PATH 里的 fnpack，其次用 fnos/.tools/fnpack，都没有就自动下载到 .tools/
# 一律出**未签名包**（--nosign）。本项目不申请、不使用开发者证书：
# 网页端安装时点一次「未经验证 → 继续」即可，不依赖应用中心的应用登记，
# 换任何一台 NAS 都不会被签名或授权卡住。代价是手机 App 里装需要先开启
# 「手动安装」开关（应用中心左侧栏最底部），开了之后同样能装。
#
# 产物：fnos/dist/ghubfreebox-<版本>-<platform>.fpk
#   platform = all 时一个包同时适配 x86_64 与 ARM64（本应用是纯 Python，无原生二进制）
set -eu
cd "$(dirname "$0")"

VERSION="$(awk -F= '/^version[[:space:]]*=/{gsub(/[[:space:]]/,"",$2); print $2}' src/manifest)"
PLATFORM="$(awk -F= '/^platform[[:space:]]*=/{gsub(/[[:space:]]/,"",$2); print $2}' src/manifest)"
PLATFORM="${PLATFORM:-x86}"

# 主程序以仓库根目录的 app/ 为准，打包前同步进 src/app/server/，避免两份代码漂移
rm -rf src/app/server
mkdir -p src/app/server
cp ../app/main.py src/app/server/main.py
cp -r ../app/web src/app/server/web

FNPACK="${FNPACK:-}"
if [ -z "$FNPACK" ]; then
    if command -v fnpack >/dev/null 2>&1; then
        FNPACK="$(command -v fnpack)"
    elif [ -x .tools/fnpack ]; then
        FNPACK="$PWD/.tools/fnpack"
    else
        mkdir -p .tools
        URL="https://static2.fnnas.com/fnpack/fnpack-1.3.3-linux-amd64"
        case "$(uname -m)" in
            aarch64|arm64) URL="https://static2.fnnas.com/fnpack/fnpack-1.3.3-linux-arm" ;;
        esac
        echo "下载 fnpack: $URL"
        curl -fsSL -o .tools/fnpack "$URL"
        chmod +x .tools/fnpack
        FNPACK="$PWD/.tools/fnpack"
    fi
fi

echo "出未签名包（网页端安装点「未经验证 → 继续」即可）"
"$FNPACK" build -d src --nosign
mkdir -p dist
OUT="dist/ghubfreebox-${VERSION}-${PLATFORM}.fpk"
mv -f ghubfreebox.fpk "$OUT"
echo "完成：$OUT"
