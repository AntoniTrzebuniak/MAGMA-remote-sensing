# Obrysy lawy i maska do ko-rejestracji

## Pliki
- `lava_outlines.gpkg` (EPSG:32627)
  - `outlines`: 12 erupcji 2021–2025, jeden obiekt na erupcję
  - `mask_coreg`: maska obszarów zmiennych termicznie, do wyłączenia z ko-rejestracji
- `lava_outlines_raw/`: dane źródłowe bez zmian

## Źródła
- Lawa: WFS https://gis.natt.is/geoserver/wfs, warstwa `LMI_vektor:goslok_reykjaneselda`
  („Hraun Reykjaneselda 2021–2025”), pobrane [data] → `lava_outlines_raw/goslok_reykjaneselda.json`.
  © Náttúrufræðistofnun Íslands, CC BY 4.0.
- Wały Nátthagi (2021): ten sam WFS, warstwa [nazwa z GetCapabilities], pobrane [24.11.2026]
  → `lava_outlines_raw/natt_varnargardar.geojson`. © Náttúrufræðistofnun Íslands, CC BY 4.0.
- Elektrownia Svartsengi (power=plant), Blue Lagoon (natural=water), wał przy Grindavíku (man_made=dyke):
  OpenStreetMap przez QuickOSM, zasięg warstwy `outlines`, pobrane [01.12.2026]
  [→ `lava_outlines_raw/osm_svartsengi.gpkg`]. © OpenStreetMap contributors, ODbL.

## Przekształcenia
1. Reprojekcja do EPSG:32627, Napraw geometrie.
2. Pole `event` przypisane po dacie początku erupcji, nazwy zgodne z `eruptions.csv`.
3. Pola: `dags_upphaf_goss` → `start_date`, `dags_goslok` → `end_date`, `dags_heimildar` → `outline_date`;
   usunięte `fid`, `id`, `layer`, `stada`; zachowane `km2`, `km3`, `vinnuheiti`, `source`.
4. `mask_coreg` = bufor 300 m wokół `outlines` + bufor 100 m wokół wałów Nátthagi, elektrowni,
   Blue Lagoon i wału OSM; złączone i zagregowane w jeden obiekt.

## Uwagi
- Sundhnukur 4: pole geometrii 6,14 km², a `km2` NÍ = 8,74 km². Sprawdzone: nie wynika z naprawy
  geometrii, z dziur ani z przycięcia przez Sundhnukur 5 (obrysy się nakładają). Zapytanie do NÍ: [24.11.2026].
- Meradalir 2022: obrys z 16.08.2022, erupcja trwała do 21.08.2022.
- Końce erupcji wg NÍ: Sundhnukur 2 = 16.01.2024, Sundhnukur 4 = 08.05.2024
  (w `eruptions.csv` 15.01 i 09.05; do weryfikacji).
- `source` niewypełnione przez NÍ dla 5 erupcji.
- Wały Svartsengi i Grindavík 2023–2024 nie występują w OSM poza jednym odcinkiem; w większości
  objęte buforem 300 m wokół lawy, reszta pominięta (szerokość wału ≪ piksel TIRS 100 m).

  rsr_L8.csv, rsr_L9.csv: band-average RSR OLI/OLI-2 (B6, B7), NASA (Ball_BA_RSR.v1.2, 2014; L9_OLI2_Ball_BA_RSR.v1.0, 2021), przez pakiet pyrsr 0.8.0 (GFZ, Apache-2.0); interpolacja do 1 nm, normalizacja do 1.

  - rsr_L8.csv, rsr_L9.csv: względne odpowiedzi spektralne OLI (Landsat 8, Ball_BA_RSR v1.2) i OLI-2 (Landsat 9, L9_OLI2 v1.0), pasma B6 i B7, 1500–2400 nm co 1 nm, normalizowane do 1; wyciągnięte z pakietu pyrsr.
  