#!/bin/bash
# RomanPipe 1.0 – autotest, compilazione con PyInstaller e installazione su Ubuntu
# © 2026 Edoardo Battistel · licenza BSD-3
# Uso: bash crea_eseguibile_ubuntu.sh   (dalla cartella versione_1.0; chiudere prima il programma)
set -e
cd "$(dirname "$0")"
PY="$HOME/Claude/Astropy/venv_compila/bin/python"
NOME="RomanPipe"
CLASSE="Romanpipe"           # classe vera della finestra Tk (solo l'iniziale maiuscola)

echo "=== RomanPipe 1.0 – $(date '+%d/%m/%Y %H:%M') ==="
if pgrep -f "$HOME/.local/bin/$NOME" >/dev/null 2>&1; then
    echo "Il programma è aperto: chiudilo prima (altrimenti «File di testo occupato»)."; exit 1
fi
for f in romanpipe.py motore_roman.py roman_asdf.py finestra_comune.py romanpipe.png; do
    [ -f "$f" ] || { echo "Manca $f"; exit 1; }
done
grep -q 'VERSIONE_FINESTRA = "1.1"' finestra_comune.py || echo "ATTENZIONE: finestra_comune.py non è la 1.1"
# le tabelle delle simulazioni scaricate dal Roman Research Nexus (una volta sola)
CAT="$HOME/.local/share/romanpipe/cataloghi"
mkdir -p "$CAT"
for t in hlwas_manifest.ecsv gbtds_manifest.ecsv hlwas_coadd_manifest.ecsv; do
    if [ ! -f "$CAT/$t" ] && [ -f "$HOME/Scaricati/$t" ]; then cp "$HOME/Scaricati/$t" "$CAT/"; echo "copiata $t"; fi
done

echo "--- 1. Autotest dello script (Python di sistema)"
python3 romanpipe.py --autotest 2>&1 | tee autotest_script.txt
grep -q "AUTOTEST SUPERATO" autotest_script.txt || { echo "Autotest dello script NON superato: mi fermo."; exit 1; }

echo "--- 2. Compilazione"
rm -rf build dist "$NOME.spec"
"$PY" -m PyInstaller --noconfirm --onefile --name "$NOME" \
    --add-data "romanpipe.png:." \
    --hidden-import PIL._tkinter_finder --hidden-import yaml --hidden-import lz4.block \
    --exclude-module astropy \
    romanpipe.py 2>&1 | tail -5

echo "--- 3. Autotest dell'eseguibile"
./dist/$NOME --autotest 2>&1 | tee autotest_eseguibile.txt
grep -q "AUTOTEST SUPERATO" autotest_eseguibile.txt || { echo "Autotest dell'eseguibile NON superato: non installo."; exit 1; }

echo "--- 4. Installazione"
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/icons" "$HOME/.local/share/applications"
cp "dist/$NOME" "$HOME/.local/bin/$NOME"
cp romanpipe.png "$HOME/.local/share/icons/romanpipe.png"
DESK="$HOME/.local/share/applications/romanpipe.desktop"
cat > "$DESK" <<FINE
[Desktop Entry]
Type=Application
Name=RomanPipe
Comment=Cerca, scarica e analizza i dati del telescopio spaziale Roman – © 2026 Edoardo Battistel
Exec=$HOME/.local/bin/$NOME
Icon=$HOME/.local/share/icons/romanpipe.png
Terminal=false
Categories=Education;Science;Astronomy;
StartupWMClass=$CLASSE
FINE
chmod +x "$DESK"
SCRIVANIA="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Scrivania")"
cp "$DESK" "$SCRIVANIA/" && chmod +x "$SCRIVANIA/romanpipe.desktop"
gio set "$SCRIVANIA/romanpipe.desktop" metadata::trusted true 2>/dev/null || true
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
echo "Installato: $HOME/.local/bin/$NOME (menu e Scrivania, StartupWMClass=$CLASSE)"
ls -la "$HOME/.local/bin/$NOME"
echo "=== FINE ==="
