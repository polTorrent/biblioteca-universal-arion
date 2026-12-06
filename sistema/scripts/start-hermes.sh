#!/bin/bash
# start-hermes.sh - Inicia serveis Hermes al carregar WSL
# Afegir a .bashrc o .profile: source ~/biblioteca-universal-arion/sistema/scripts/start-hermes.sh

HERMES_SCRIPTS="/home/jo/biblioteca-universal-arion/sistema/scripts"
START_SCRIPT="$HERMES_SCRIPTS/iniciar-serveis-hermes.sh"

# Només executar si el gateway no està corrent. El patró `pgrep -f "hermes gateway"`
# no encerta mai: l'argv real és `.../hermes_cli/main.py gateway run` (no hi ha la
# paraula «hermes gateway» enlloc). Es mira el PID del fitxer de bloqueig. 1-12-2026.
_hermes_gw_pid() { grep -o '"pid": *[0-9]*' /home/jo/.hermes/gateway.lock 2>/dev/null | grep -o '[0-9]*'; }
_hermes_gw_corrent() { local p; p=$(_hermes_gw_pid); [ -n "$p" ] && kill -0 "$p" 2>/dev/null; }

if ! _hermes_gw_corrent; then
    echo "Iniciant serveis Hermes..."
    if [ -x "$START_SCRIPT" ]; then
        "$START_SCRIPT"
    fi
fi