#!/bin/bash
# @file       flash_tms570.sh
# @brief      Build and flash SC (Safety Controller) on TMS570LC4357 via CCS
# @aspice     SWE.6 — Software Qualification Testing
#
# Usage:
#   ./scripts/hil/flash_tms570.sh [--build-only] [--flash-only] [--serial SERIAL]
#
# The XDS110 serial may also come from XDS110_SC. Flashing needs exactly one XDS110 attached.
# Requires: TI tiarmclang (CCS 20.4.1), UniFlash, xdsdfu

set -euo pipefail

FLAG=""
SERIAL="${XDS110_SC:-}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --build-only|--flash-only) FLAG="$1" ;;
        --serial)                  SERIAL="${2:?--serial needs a value}"; shift ;;
        *)                         echo "Unknown option: $1"; exit 1 ;;
    esac
    shift
done

PROJECT_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_DIR="${PROJECT_ROOT}/build/tms570"
ELF="${BUILD_DIR}/sc.elf"

# --- Verify binary matches current commit (MANDATORY) ---
verify_binary() {
    local elf="$1"
    local head_hash
    head_hash=$(cd "${PROJECT_ROOT}" && git rev-parse --short=8 HEAD 2>/dev/null || echo "unknown")

    if [ ! -f "${elf}" ]; then
        echo "  [FAIL] ${elf} not found. Build first."
        exit 1
    fi

    # Extract GIT_HASH burned into binary
    local binary_hash
    binary_hash=$(strings "${elf}" | grep -oE 'SC Boot \[([a-f0-9]{8})\]' | grep -oE '\[([a-f0-9]{8})\]' | tr -d '[]' || true)

    if [ -z "${binary_hash}" ]; then
        binary_hash=$(strings "${elf}" | grep -oE '\[([a-f0-9]{8})\]' | head -1 | tr -d '[]' || true)
    fi

    if [ -z "${binary_hash}" ]; then
        echo "  [FAIL] Cannot extract GIT_HASH from ${elf}"
        echo "         Binary may be corrupt or built without GIT_HASH."
        echo "         Rebuild: make -f firmware/platform/tms570/Makefile.tms570"
        exit 1
    fi

    if [ "${binary_hash}" != "${head_hash}" ]; then
        echo "  [FAIL] STALE BINARY — git hash mismatch!"
        echo "         Binary:  ${binary_hash}"
        echo "         HEAD:    ${head_hash}"
        echo "         Rebuild: make -f firmware/platform/tms570/Makefile.tms570"
        exit 1
    fi

    echo "  [OK] Binary verified: SC [${binary_hash}]"
}

echo "=== TMS570 SC (Safety Controller) ==="

# --- Build ---
if [ "${FLAG}" != "--flash-only" ]; then
    echo "  Building SC..."
    make -f "${PROJECT_ROOT}/firmware/platform/tms570/Makefile.tms570" \
        -C "${PROJECT_ROOT}" \
        -j"$(nproc)"
    echo "  [OK] Build complete"
    tiarmsize "${ELF}" 2>/dev/null || echo "  (tiarmsize not in PATH, skipping size report)"
fi

# --- Flash ---
if [ "${FLAG}" != "--build-only" ]; then
    # Pre-flash: verify binary is from current commit
    verify_binary "${ELF}"

    # One probe, named: DSLite has no serial option and takes the first XDS110 it finds.
    if ! command -v xdsdfu >/dev/null; then
        echo "  [FAIL] xdsdfu not found: the attached XDS110 probes cannot be listed"
        exit 1
    fi
    mapfile -t PROBES < <(xdsdfu -e | sed -n 's/.*Serial Num:[[:space:]]*\([^[:space:]]*\).*/\1/p')
    if [ "${#PROBES[@]}" -ne 1 ]; then
        echo "  [FAIL] ${#PROBES[@]} XDS110 probes attached: attach exactly the SC board"
        exit 1
    fi
    SERIAL="${SERIAL:-${PROBES[0]}}"
    if [ "${SERIAL}" != "${PROBES[0]}" ] || [[ ! "${SERIAL}" =~ ^[A-Za-z0-9]+$ ]]; then
        echo "  [FAIL] the attached XDS110 does not have the serial ${SERIAL}"
        exit 1
    fi

    echo "  Flashing SC via UniFlash CLI..."
    # UniFlash CLI path (typical CCS install)
    UNIFLASH="${UNIFLASH_PATH:-/opt/ti/uniflash/dslite.sh}"
    if [ ! -f "${UNIFLASH}" ]; then
        # Windows fallback
        UNIFLASH="${UNIFLASH_PATH:-C:/ti/uniflash_8.8.0/dslite.bat}"
    fi
    if [ ! -f "${UNIFLASH}" ]; then
        echo "  [FAIL] UniFlash not found at ${UNIFLASH}: nothing was written"
        echo "  Flash manually: CCS → Debug → Load Program → ${ELF}"
        exit 1
    fi

    # The serial goes into a copy of the target configuration, the way CCS writes "Select by serial number".
    CCXML="${BUILD_DIR}/sc-xds110-${SERIAL}.ccxml"
    awk -v serial="${SERIAL}" '
        /<platform / && !done {
            print "            <property Type=\"choicelist\" Value=\"1\" id=\"Debug Probe Selection\">"
            print "                <choice Name=\"Select by serial number\" value=\"0\">"
            print "                    <property Type=\"stringfield\" Value=\"" serial "\" id=\"-- Enter the serial number\"/>"
            print "                </choice>"
            print "            </property>"
            done = 1
        }
        { print }
    ' "${PROJECT_ROOT}/firmware/ecu/sc/TMS570LC43xx_XDS110.ccxml" > "${CCXML}"
    if ! grep -q "Value=\"${SERIAL}\"" "${CCXML}"; then
        echo "  [FAIL] the serial could not be written into the target configuration"
        exit 1
    fi

    "${UNIFLASH}" --config="${CCXML}" -f -v "${ELF}" 2>&1 | tail -5
    echo "  [OK] SC flashed [$(cd "${PROJECT_ROOT}" && git rev-parse --short=8 HEAD)]"
fi
