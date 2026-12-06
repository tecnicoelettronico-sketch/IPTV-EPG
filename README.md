# IPTV EPG Auto-Updater (`epg.xml.gz`)

Genera automaticamente un file `epg.xml.gz` compresso (XMLTV) calibrato sui canali estratti dal `.dat` (Italia, Adulti, Svizzera, Germania, Austria, Francia, Spagna, UK e Sport internazionali), aggiornato due volte al giorno tramite GitHub Actions.

## Struttura
- `channels.json`: elenco canali sanitizzato (nessun link streaming o credenziale).
- `aliases.json`: tabella di corrispondenza ID/nomi e canali timeshift (`+1`, `+2`, `+3`, `+4`).
- `build_epg.py`: scarica le sorgenti XMLTV pubbliche, abbina i canali e genera `epg.xml.gz`.
- `.github/workflows/update-epg.yml`: esecuzione automatica ogni 12 ore su GitHub Actions.
- `extract_dat.py`: script opzionale per rigenerare `channels.json` da un nuovo `.dat`.

## Link finale per OTT Navigator
Sostituisci `TUO_UTENTE` e `NOME_REPO` con il tuo username GitHub e il nome del repository pubblico:

```text
https://raw.githubusercontent.com/TUO_UTENTE/NOME_REPO/main/epg.xml.gz
```
