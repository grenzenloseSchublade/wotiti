---
description: "WoTiTi – Lokale Zeiterfassung mit Pomodoro, Wochen-/Monatsübersicht und Analysen. Kostenlos, Open-Source, Daten bleiben lokal. Desktop-App für Windows und Linux."
keywords: ["Zeiterfassung", "Pomodoro Timer", "Arbeitszeit Tracker", "Open-Source", "lokal", "Python"]
---

# WoTiTi
## Lokale Zeiterfassung mit Pomodoro und Analysen

> **Fokussiertes Arbeiten, ohne Cloud. Kostenlos. Open-Source.**

WoTiTi ist eine **lokal ausführbare Desktop-Anwendung** zur einfachen Erfassung von Arbeitszeiten und detaillierten Arbeitszeitanalysen. Perfekt für:

- ✅ **Fokussiertes Arbeiten** mit integrierter Pomodoro-Methode
- ✅ **Datenschutz** – Daten bleiben lokal, keine Cloud-Abhängigkeit
- ✅ **Doppelte Zeiterfassung** – Übertragen-Ansicht für den Übertrag ins Firmensystem
- ✅ **Detaillierte Analysen** – interaktive Dashboards & Statistiken
- ✅ **Kosten­frei & quelloffen** – MIT-Lizenz, GitHub-Hosting

---

## Das Problem

Kommerzielle Zeiterfassungs-Tools sind:
- **Cloud-abhängig** → Datenschutz-Unsicherheit
- **Kompliziert** → zu viele Klicks für einfaches Tracking
- **Kostenpflichtig** → Lizenzen pro Nutzer
- **Lockout** → Bindung an propriet­äre Systeme

---

## Die Lösung: WoTiTi

| Merkmal | Beschreibung |
|---------|------------|
| **Schnelles Tracking** | Start, Pause, Stop – in 2 Sekunden |
| **Pomodoro-Built-in** | Fokussierte Arbeitsintervalle, automatische Pausenverwaltung (optional) |
| **Woche, Monat, Gleitzeit** | Wochen- und Monatsübersicht mit Soll/Saldo, Abwesenheiten, Gleitzeit-Saldo |
| **Analysen** | Dashboard mit 5 Tabs: KW-Report, Übersicht, Grundlagen, Projekte & Muster, Zeitreihen |
| **Vollständig Lokal** | SQLite-Datenbasis, keine Internetverbindung nötig |
| **Farbschemata** | Dashboard in Modern oder Synthwave – deutschsprachige UI |
| **Plattform-übergreifend** | Linux und Windows, native Builds verfügbar |

---

## Kernfunktionen

- **Zeiterfassung**: Start, Pause, Stop mit Benutzer- und Projektzuordnung (Auswahllisten, neue Projekte über **Neu...**)
- **Nacherfassen & Korrigieren**: Sessions per Doppelklick bearbeiten, Zeit nachtragen (`Strg+Umschalt+N`), Rückgängig (`Strg+Z`)
- **Übertragen-Ansicht** (`Strg+U`): ein Tag, eine Zeile je Projekt, optional gerundet, kopieren und abhaken
- **Wochen- und Monatsübersicht**: Balkendiagramm Mo–So, Kalender mit fehlenden Arbeitstagen, Soll/Saldo, optional Gleitzeit-Saldo
- **Abwesenheiten**: Urlaub, Krank, Frei (Gleitzeittag), auch halbe Tage und Zeiträume
- **Wochenprognose**: Median der letzten 8 Wochen, erwarteter Wochensaldo
- **Erinnerungen**: kein Timer läuft, offene Übertragungen, Arbeitstage ohne Eintrag; Hinweise zum Arbeitszeitgesetz
- **Auto-Stop** bei Inaktivität (Standard 60 min) und Standby, jeweils rückdatiert
- **Pomodoro**: Konfigurierbare Arbeits- und Pausenintervalle (Standard: 25/5 min)
- **Mini-Modus**: Kompakte Always-on-Top-Ansicht (`Strg+M`)
- **KI-Assistent** (optional, standardmäßig aus): Stichpunkte → Buchungstext, auch lokal via Ollama/LM Studio
- **Analytics-Dashboard**: 5 Tabs – KW-Report, Übersicht, Grundlagen, Projekte & Muster, Zeitreihen; CSV-Export
- **Tastenkürzel**: `Strg+S` (Start), `Strg+P` (Pause), `Strg+E` (Stop), `Strg+U` (Übertragen), `Strg+1…9` (Projekt)

Siehe [Dokumentation](guide/dokumentation.md) für die vollständige Funktionsreferenz.

---

## Schnellstart

### Option 1: Download (einfachste Variante)

Lade die neueste **vorgebaute Version** von der **[Release-Seite](https://github.com/grenzenloseSchublade/wotiti/releases/latest)** herunter:
- **Windows x64**: [wotiti_2_6_1-win-x64.zip](https://github.com/grenzenloseSchublade/wotiti/releases/download/v2.6.1/wotiti_2_6_1-win-x64.zip)
- **Linux x64**: [wotiti_2_6_1-linux-x64.zip](https://github.com/grenzenloseSchublade/wotiti/releases/download/v2.6.1/wotiti_2_6_1-linux-x64.zip)
- Was ist neu: [Release-Notizen v2.6.1](https://github.com/grenzenloseSchublade/wotiti/releases/tag/v2.6.1)

Entpacken → im Ordner `wotiti` die `wotiti.exe` (Linux: `./wotiti`) starten. Fertig.

!!! warning "Update"
    Neue Versionen in einen **neuen** Ordner entpacken und den alten Ordner `data` hinüberkopieren – das ZIP enthält eine leere Datenbank. Siehe [Update auf eine neue Version](installation/index.md#update).

### Option 2: Aus Quellcode

```bash
# Repository klonen
git clone https://github.com/grenzenloseSchublade/wotiti.git
cd wotiti

# Abhängigkeiten installieren (stats = Auswertungs-Dashboard)
pip install uv
uv sync --extra stats

# Anwendung starten
uv run python src/main.py
```

### Option 3: Selbst bauen

```bash
# Linux
./build.sh

# Windows
.\build_windows.ps1
```

**Mehr Details?** Siehe [Installations-Guide](installation/index.md)

---

## Erste Schritte

1. **Projekt anlegen**: Knopf **Neu...** neben der Projektauswahl (Benutzer = Windows-Anmeldename ist vorausgewählt)
2. **Timer starten** (`Strg+S`) → Arbeit beginnen
3. **Übertragen** (`Strg+U`) → Zeiten ins Firmensystem übernehmen und abhaken
4. **Dashboard öffnen** → **Extras → Auswertung (Dashboard)** öffnet die Analysen im Browser

Siehe [Dokumentation](guide/dokumentation.md) für detaillierte Arbeitsabläufe.

---

## Vergleich mit Alternativen

| Feature | WoTiTi | Toggl | Clockify | Timesheet |
|---------|--------|-------|----------|-----------|
| **Lokal** | ✅ | ❌ | ❌ | ✅/❌ |
| **Kostenlos** | ✅ | ⚠️ | ⚠️ | ✅ |
| **Open-Source** | ✅ | ❌ | ❌ | ✅ |
| **Pomodoro** | ✅ | ❌ | ⚠️ | ⚠️ |
| **Desktop-App** | ✅ | ⚠️ | ⚠️ | ✅ |
| **Analyseplots** | ✅ | ⚠️ | ❌ | ❌ |

---

## Datenschutz und Sicherheit

- ✅ **Offline** – Keine Cloud-Anbindung; einzige Ausnahme ist der optionale, standardmäßig ausgeschaltete KI-Assistent (sendet nur nach Vorschau, auch rein lokal via Ollama/LM Studio nutzbar)
- ✅ **Keine Telemetrie** – Keine Nachverfolgung Ihrer Daten
- ✅ **Quelloffen (MIT)** – Vollständige Transparenz, Peer-Review möglich
- ✅ **Lokale SQLite** – Sie kontrollieren, wo Ihre Daten gespeichert werden

---

## Systemanforderungen

- **OS**: Windows 10/11 oder Linux (jeweils x64)
- **Speicher**: ca. 400–500 MB (Standalone-Build, entpackt)
- **Python** (bei Quellcode-Ausführung): 3.10–3.13

---

## Contributing

WoTiTi ist Open-Source und freut sich über Beiträge!

- **Feature-Ideen?** Öffne ein [GitHub Issue](https://github.com/grenzenloseSchublade/wotiti/issues)
- **Bug gefunden?** [Report hier](https://github.com/grenzenloseSchublade/wotiti/issues/new)
- **Code-Beitrag?** [Fork & Pull Request](contributing-guide.md)

Siehe [Contributing Guide](contributing-guide.md) für Details.

---

## Lizenz

WoTiTi ist unter der **MIT-Lizenz** lizenziert.

---

## Links

- **GitHub Repository**: [grenzenloseSchublade/wotiti](https://github.com/grenzenloseSchublade/wotiti)
- **Releases & Downloads**: [GitHub Releases](https://github.com/grenzenloseSchublade/wotiti/releases/latest)
- **Issues & Diskussionen**: [GitHub Discussions](https://github.com/grenzenloseSchublade/wotiti/discussions)

---

<div style="margin-top: 3rem; padding: 2rem; background: linear-gradient(135deg, #00BCD4 0%, #E91E63 100%); color: white; border-radius: 8px; text-align: center;">
  <h3>Bereit loszulegen?</h3>
  <p>WoTiTi ist kostenlos und kann sofort heruntergeladen werden.</p>
  <a href="https://github.com/grenzenloseSchublade/wotiti/releases/latest" style="
    display: inline-block;
    background: white;
    color: #00BCD4;
    padding: 12px 24px;
    border-radius: 4px;
    text-decoration: none;
    font-weight: bold;
    margin-top: 1rem;
  ">Jetzt herunterladen</a>
</div>

---

**Fragen?** Siehe [Dokumentation](guide/dokumentation.md) oder öffne ein [Issue auf GitHub](https://github.com/grenzenloseSchublade/wotiti/issues).

---

<!-- JSON-LD Structured Data for SEO -->
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "SoftwareApplication",
  "name": "WoTiTi – Work Time Tracker & Insights",
  "description": "Lokale Open-Source Zeiterfassung mit Pomodoro-Funktion und Analyse-Dashboard für fokussiertes Arbeiten. Kostenlos, Desktop-App für Linux und Windows.",
  "url": "https://grenzenloseSchublade.github.io/wotiti/",
  "applicationCategory": "BusinessApplication",
  "applicationSubCategory": "Time Tracking",
  "offers": {
    "@type": "Offer",
    "price": "0",
    "priceCurrency": "EUR"
  },
  "operatingSystem": ["Linux", "Windows"],
  "downloadUrl": "https://github.com/grenzenloseSchublade/wotiti/releases/latest",
  "license": "https://opensource.org/licenses/MIT",
  "runtimePlatform": "Python 3.10–3.13",
  "keywords": ["Zeiterfassung", "Pomodoro", "Time Tracking", "Desktop App", "Open Source", "Produktivität"],
  "author": {
    "@type": "Organization",
    "name": "WoTiTi Contributors",
    "url": "https://github.com/grenzenloseSchublade/wotiti"
  }
}
</script>
