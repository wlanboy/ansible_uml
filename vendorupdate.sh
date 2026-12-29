#!/usr/bin/env bash
# Holt die Browser-Bibliotheken von jsDelivr nach src/ansible_uml/static/vendor/.
#
#   ./vendorupdate.sh                        neueste Versionen
#   ./vendorupdate.sh mermaid@12.3.0         einzelne Pakete auf eine Version festlegen
#   ./vendorupdate.sh --no-commit            nur aktualisieren, nicht committen
#
# Jede Datei wird gegen den SHA-256-Hash aus der jsDelivr-API geprüft.
# Die geladenen Versionen stehen danach in vendor/VERSIONS.
# Hat sich in vendor/ etwas geändert, wird nur vendor/ committet (kein Push).
# Benötigt curl, jq, openssl und git.

set -euo pipefail

cd "$(dirname "$0")"

VENDOR_DIR="src/ansible_uml/static/vendor"
API="https://data.jsdelivr.com/v1/packages/npm"
CDN="https://cdn.jsdelivr.net/npm"
# Paket ; Unterordner in vendor/ ; Regex auf Dateipfade im Paket ; Präfix, der vom Pfad entfällt ; Versionsbereich
# Mermaid bleibt auf 12: Ab 13 entfallen HTML-Labels und damit die fa:fa-Icons in den Nodes (siehe mermaid.py).
# Font Awesome behält css/ und webfonts/, weil die CSS-Datei die Fonts relativ lädt.
LIBS=(
    'mermaid;mermaid;^/dist/mermaid\.min\.js$;/dist;12'
    'svg-pan-zoom;svg-pan-zoom;^/dist/svg-pan-zoom\.min\.js$;/dist;latest'
    'html-to-image;html-to-image;^/dist/html-to-image\.js$;/dist;latest'
    '@fortawesome/fontawesome-free;fontawesome;^/(css/all\.min\.css|webfonts/.*\.woff2)$;;latest'
)

for tool in curl jq openssl git; do
    command -v "$tool" >/dev/null || { echo "Fehler: $tool fehlt" >&2; exit 1; }
done

# Festgelegte Versionen aus den Argumenten (paket@version, Scope-Pakete mit führendem @)
declare -A PINNED=()
COMMIT=1
for arg in "$@"; do
    if [[ "$arg" == "--no-commit" ]]; then
        COMMIT=0
        continue
    fi
    [[ "${arg#@}" == *@* ]] || { echo "Fehler: '$arg' ist nicht im Format paket@version" >&2; exit 1; }
    pkg="${arg%@*}"
    printf '%s\n' "${LIBS[@]}" | grep -qF "$pkg;" || { echo "Fehler: unbekanntes Paket '$pkg'" >&2; exit 1; }
    PINNED["$pkg"]="${arg##*@}"
done

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

mkdir -p "$VENDOR_DIR"
STAGE="$TMP_DIR/stage"
mkdir -p "$STAGE"
versions_file="$TMP_DIR/VERSIONS"
echo "# Erzeugt von vendorupdate.sh, Format: paket version" > "$versions_file"
summary=()

for entry in "${LIBS[@]}"; do
    IFS=';' read -r pkg subdir regex prefix spec <<< "$entry"
    wanted="${PINNED[$pkg]:-$spec}"

    version="$(curl -fsS "$API/$pkg/resolved?specifier=$wanted" | jq -r '.version // empty')"
    [[ -n "$version" ]] || { echo "Fehler: keine Version für $pkg@$wanted gefunden" >&2; exit 1; }

    listing="$(curl -fsS "$API/$pkg@$version?structure=flat")"
    mapfile -t files < <(jq -r --arg re "$regex" '.files[] | select(.name | test($re)) | .name' <<< "$listing")
    (( ${#files[@]} > 0 )) || { echo "Fehler: keine Dateien für $pkg@$version gefunden" >&2; exit 1; }

    for file in "${files[@]}"; do
        expected="$(jq -r --arg f "$file" '.files[] | select(.name == $f) | .hash' <<< "$listing")"
        target="$STAGE/$subdir/${file#"$prefix"/}"
        mkdir -p "$(dirname "$target")"
        curl -fsS -o "$target" "$CDN/$pkg@$version$file"
        actual="$(openssl dgst -sha256 -binary "$target" | base64)"
        if [[ "$actual" != "$expected" ]]; then
            echo "Fehler: Hash von $pkg@$version$file stimmt nicht (erwartet $expected, erhalten $actual)" >&2
            exit 1
        fi
    done

    old="$(grep -F "$pkg " "$VENDOR_DIR/VERSIONS" 2>/dev/null | cut -d' ' -f2 || true)"
    echo "$pkg $version" >> "$versions_file"
    echo "$pkg: ${old:-keine} -> $version (${#files[@]} Dateien)"
    summary+=("$pkg $version")
done

# Erst ersetzen, wenn alle Downloads geklappt haben
for entry in "${LIBS[@]}"; do
    IFS=';' read -r _ subdir _ <<< "$entry"
    rm -rf "${VENDOR_DIR:?}/$subdir"
    mv "$STAGE/$subdir" "$VENDOR_DIR/$subdir"
done
mv "$versions_file" "$VENDOR_DIR/VERSIONS"

echo "Fertig, Stand in $VENDOR_DIR/VERSIONS"

if (( COMMIT == 0 )); then
    exit 0
fi
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "Kein Git-Repository, Commit übersprungen" >&2
    exit 0
fi
if [[ -z "$(git status --porcelain -- "$VENDOR_DIR")" ]]; then
    echo "Keine Änderungen in $VENDOR_DIR/, kein Commit"
    exit 0
fi

# Nur vendor/ committen, andere vorgemerkte Änderungen bleiben unberührt
git add -- "$VENDOR_DIR"
joined="$(printf "%s, " "${summary[@]}")"
message="chore: Update vendor libraries (${joined%, })"
git commit -m "$message" -- "$VENDOR_DIR"
