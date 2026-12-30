#!/usr/bin/env bash
# Approved fail-closed AER standalone Linux x86_64 runtime installer.
# Downloads the compiled `aer` binary and `SHA256SUMS` from the public
# release repository (default: frank8ai/aer-verify-action), verifies the
# exact SHA-256 digest with `sha256sum -c --strict`, and adds it to GITHUB_PATH.
set -euo pipefail

if command -v aer >/dev/null 2>&1; then
  echo "AER runtime already present on PATH: $(command -v aer)"
  exit 0
fi

if python3 -m aer --version >/dev/null 2>&1; then
  echo "AER runtime already available via python3 -m aer."
  exit 0
fi

OS="$(uname -s)"
ARCH="$(uname -m)"
if [ "$OS" != "Linux" ] || [ "$ARCH" != "x86_64" ]; then
  echo "::error::AER Verify binary distribution currently only supports Linux x86_64. Detected: ${OS}-${ARCH}."
  exit 1
fi

VERSION="${AER_RUNTIME_VERSION:-}"
if [ -z "$VERSION" ]; then
  echo "::error::AER runtime installer requires an explicit release tag (AER_RUNTIME_VERSION)."
  exit 2
fi

TAG="$VERSION"
if [[ ! "$TAG" =~ ^v ]]; then
  TAG="v${TAG}"
fi

REPO="${AER_RELEASE_REPO:-frank8ai/aer-verify-action}"
BIN_DIR="${RUNNER_TEMP:-/tmp}/aer-bin-${TAG}"
mkdir -p "$BIN_DIR"
BINARY="$BIN_DIR/aer"
SUMS_FILE="$BIN_DIR/SHA256SUMS"
DOWNLOAD_URL="https://github.com/${REPO}/releases/download/${TAG}"

echo "Downloading approved AER Verify standalone runtime ${TAG} from ${REPO}..."
if command -v gh >/dev/null 2>&1 && [ -n "${GH_TOKEN:-${GITHUB_TOKEN:-}}" ]; then
  gh release download "${TAG}" --repo "${REPO}" --pattern "aer" --output "$BINARY" --clobber 2>/dev/null || \
    curl -fsSL --retry 3 "${DOWNLOAD_URL}/aer" -o "$BINARY"
  gh release download "${TAG}" --repo "${REPO}" --pattern "SHA256SUMS" --output "$SUMS_FILE" --clobber 2>/dev/null || \
    curl -fsSL --retry 3 "${DOWNLOAD_URL}/SHA256SUMS" -o "$SUMS_FILE"
else
  curl -fsSL --retry 3 "${DOWNLOAD_URL}/aer" -o "$BINARY"
  curl -fsSL --retry 3 "${DOWNLOAD_URL}/SHA256SUMS" -o "$SUMS_FILE"
fi

echo "Verifying artifact SHA256 checksum..."
EXPECTED_SHA="$(awk '$2 == "aer" || $2 == "*aer" || $2 ~ "(^|/)aer$" {print $1; exit}' "$SUMS_FILE" 2>/dev/null || true)"
if [ -z "$EXPECTED_SHA" ]; then
  EXPECTED_SHA="$(grep -oE '[0-9a-fA-F]{64}' "$SUMS_FILE" | head -n 1 2>/dev/null || true)"
fi
CLEAN_SHA="$(echo "$EXPECTED_SHA" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
if [[ ! "$CLEAN_SHA" =~ ^[0-9a-f]{64}$ ]]; then
  echo "::error::Could not parse valid 64-hex aer digest from SHA256SUMS"
  exit 1
fi
echo "${CLEAN_SHA}  ${BINARY}" | sha256sum -c --strict
chmod +x "$BINARY"

if [ -n "${GITHUB_PATH:-}" ]; then
  echo "$BIN_DIR" >> "$GITHUB_PATH"
fi
export PATH="$BIN_DIR:$PATH"
echo "AER standalone binary ${TAG} installed and SHA256 verified."
