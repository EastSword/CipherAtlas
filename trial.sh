#!/bin/sh
# Keep the real catalogue and its login intact while trying first-run setup.
set -eu
cd "$(dirname "$0")"
umask 077
mkdir -p data/trials
CG_DATA=$(mktemp -d "$PWD/data/trials/trial-XXXXXXXX")
CG_PORT=18790
CG_TRIAL=1
export CG_DATA CG_PORT CG_TRIAL
printf '本机试用数据保存在 %s\n' "$CG_DATA"
exec ./run.sh
