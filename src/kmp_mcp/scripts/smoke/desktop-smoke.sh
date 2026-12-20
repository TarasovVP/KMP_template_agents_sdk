#!/usr/bin/env bash
# Behavioural smoke for desktop, the one way to run it (build-all.sh uses this too). Does NOT run `mvn compile`:
# run `mvn -f KMP_template_desktop/pom.xml -o compile` first so target/classes is current.
# The checks themselves are in DesktopSmoke.java next to this file.
# Usage: scripts/smoke/desktop-smoke.sh
set -u
ROOT="${KMP_AGENTS_ROOT:?set KMP_AGENTS_ROOT to the harness root}"
D="$ROOT/KMP_template_desktop"

[ -d "$D/target/classes" ] || { echo "desktop-smoke: $D/target/classes is missing; run mvn -f KMP_template_desktop/pom.xml -o compile first" >&2; exit 2; }
cp_file="$(mktemp)"
mvn -B -o -q -f "$D/pom.xml" dependency:build-classpath -Dmdep.outputFile="$cp_file" || { rm -f "$cp_file"; echo "desktop-smoke: cannot build the classpath" >&2; exit 2; }
classpath="$(cat "$cp_file"):$D/target/classes"
rm -f "$cp_file"
exec java --class-path "$classpath" "$(dirname "$0")/DesktopSmoke.java"
