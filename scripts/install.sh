#!/bin/sh
# Usage: curl -fsSL https://mecha.industries/api/install.sh | sh

set -e

BINARY_NAME="mecha10"
INSTALL_DIR="${MECHA10_INSTALL_DIR:-$HOME/.local/bin}"
API_BASE="${MECHA10_API_URL:-https://mecha.industries/api}"

if [ -t 1 ]; then
    RED='\033[0;31m'
    GREEN='\033[0;32m'
    YELLOW='\033[1;33m'
    BLUE='\033[0;34m'
    NC='\033[0m'
else
    RED=''
    GREEN=''
    YELLOW=''
    BLUE=''
    NC=''
fi

info() {
    printf "${BLUE}==>${NC} %s\n" "$1"
}

success() {
    printf "${GREEN}==>${NC} %s\n" "$1"
}

warn() {
    printf "${YELLOW}Warning:${NC} %s\n" "$1"
}

error() {
    printf "${RED}Error:${NC} %s\n" "$1" >&2
    exit 1
}

detect_os() {
    case "$(uname -s)" in
        Darwin)
            echo "darwin"
            ;;
        Linux)
            echo "linux"
            ;;
        MINGW*|MSYS*|CYGWIN*)
            echo "windows"
            ;;
        *)
            error "Unsupported operating system: $(uname -s)"
            ;;
    esac
}

detect_arch() {
    case "$(uname -m)" in
        x86_64|amd64)
            echo "x86_64"
            ;;
        arm64|aarch64)
            echo "aarch64"
            ;;
        *)
            error "Unsupported architecture: $(uname -m)"
            ;;
    esac
}

download() {
    url="$1"
    output="$2"

    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$url" -o "$output"
    elif command -v wget >/dev/null 2>&1; then
        wget -q "$url" -O "$output"
    else
        error "Neither curl nor wget found. Please install one of them."
    fi
}

verify_version() {
    binary_path="$1"
    expected_version="$2"
    version_flag="${3:---version}"

    if ! version_output=$("$binary_path" "$version_flag" 2>&1); then
        return 2
    fi

    actual_version=$(printf '%s' "$version_output" | grep -oE '[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.+-]*' | head -n1)

    if [ -z "$actual_version" ]; then
        error "Installed binary '$binary_path' ran '$version_flag' but reported no recognizable version string (output: '$version_output'). The download may be corrupt or incomplete."
    fi

    if [ -n "$expected_version" ]; then
        requested_version="${expected_version#v}"
        reported_version="${actual_version#v}"
        if [ "$requested_version" != "$reported_version" ]; then
            error "Version mismatch after install: requested '$expected_version' but installed binary '$binary_path' reports '$actual_version'. The download may be stale or corrupt — please retry."
        fi
    fi

    success "Verified installed binary reports version: $actual_version"
    return 0
}

main() {
    info "Detecting system..."
    OS=$(detect_os)
    ARCH=$(detect_arch)

    info "OS: $OS, Architecture: $ARCH"

    info "Installing mecha10 (version: ${MECHA10_VERSION:-latest})..."

    ARCHIVE_NAME="${BINARY_NAME}.tar.gz"
    DOWNLOAD_URL="${API_BASE}/downloads/cli?os=${OS}&arch=${ARCH}${MECHA10_VERSION:+&version=${MECHA10_VERSION}}"

    TMP_DIR=$(mktemp -d)
    trap 'rm -rf "$TMP_DIR"' EXIT

    info "Downloading from ${DOWNLOAD_URL}..."
    download "$DOWNLOAD_URL" "$TMP_DIR/$ARCHIVE_NAME" || error "Failed to download. Check if release exists for your platform."

    info "Extracting..."
    tar -xzf "$TMP_DIR/$ARCHIVE_NAME" -C "$TMP_DIR"

    mkdir -p "$INSTALL_DIR"

    info "Installing to ${INSTALL_DIR}/${BINARY_NAME}..."
    mv "$TMP_DIR/${BINARY_NAME}" "$INSTALL_DIR/${BINARY_NAME}"
    chmod +x "$INSTALL_DIR/${BINARY_NAME}"

    if [ -x "$INSTALL_DIR/${BINARY_NAME}" ]; then
        success "Successfully installed mecha10 to ${INSTALL_DIR}/${BINARY_NAME}"
    else
        error "Installation failed"
    fi

    info "Verifying installed version..."
    if ! verify_version "$INSTALL_DIR/${BINARY_NAME}" "$MECHA10_VERSION" "--version"; then
        error "Installed mecha10 binary did not respond to --version as expected. The download or install may be corrupt — please retry."
    fi

    case ":$PATH:" in
        *":$INSTALL_DIR:"*)
            ;;
        *)
            warn "$INSTALL_DIR is not in your PATH"
            echo ""
            echo "Add it to your shell profile:"
            echo ""
            echo "  # For bash (~/.bashrc or ~/.bash_profile)"
            echo "  export PATH=\"\$HOME/.local/bin:\$PATH\""
            echo ""
            echo "  # For zsh (~/.zshrc)"
            echo "  export PATH=\"\$HOME/.local/bin:\$PATH\""
            echo ""
            echo "  # For fish (~/.config/fish/config.fish)"
            echo "  set -gx PATH \$HOME/.local/bin \$PATH"
            echo ""
            ;;
    esac

    echo ""
    success "Run 'mecha10 init' to get started!"
}

main "$@"
