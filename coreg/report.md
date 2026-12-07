# Raport koregistracji

## Podsumowanie

- Liczba scen: **668**
- Sukcesy: **135**
- Porażki: **533**

| Zbiór | Liczba | OK | Porażka |
|---|---:|---:|---:|
| Landsat nocny | 495 | 30 | 465 |
| EnMAP dzienny | 170 | 105 | 65 |
| EnMAP nocny SWIR | 2 | 0 | 2 |
| EnMAP nocny VNIR | 1 | 0 | 1 |

## Rozkład przesunięć (wyłącznie status=ok)

| Zbiór | n | mediana dx [m] | średnia dx [m] | std dx [m] | mediana dy [m] | średnia dy [m] | std dy [m] |
|---|---:|---:|---:|---:|---:|---:|---:|
| Landsat nocny | 30 | -13.558 | -11.035 | 7.372 | -16.981 | -18.332 | 10.266 |
| EnMAP dzienny | 105 | 0.157 | 0.582 | 9.278 | 9.403 | 9.685 | 16.551 |
| EnMAP nocny SWIR | 0 | nan | nan | nan | nan | nan | nan |
| EnMAP nocny VNIR | 0 | nan | nan | nan | nan | nan | nan |


| Oś | mediana [m] | średnia [m] | std [m] | min [m] | max [m] |
|---|---:|---:|---:|---:|---:|
| dx | -1.210 | -2.000 | 10.103 | -28.350 | 26.607 |
| dy | 7.198 | 3.459 | 19.290 | -45.371 | 51.724 |

## Wyniki testu lokalnego

Wykonano test dla 8 scen w 20 oknach (mediana rozstępu: 0.326 px, maks.: 0.673 px; 6/8 scen poniżej 0.5 px).

## Porażki i przyczyny

- niska reliability lub za mało wspólnych pikseli: **56**
- niska korelacja przybrzeżna (0.000): **13**
- reszta dx=-29.87 m, dy=-29.87 m (1.41 px); niska korelacja przybrzeżna (0.000): **2**
- reszta dx=+2.83 m, dy=-15.02 m (0.51 px): **2**
- reszta dx=-30.00 m, dy=-0.00 m (1.00 px); niska korelacja przybrzeżna (0.000): **2**
- reszta dx=-30.00 m, dy=+44.99 m (1.80 px); niska korelacja przybrzeżna (0.000): **2**
- reszta dx=-29.87 m, dy=-44.99 m (1.80 px); niska korelacja przybrzeżna (0.000): **2**
- reszta dx=+43.08 m, dy=-43.08 m (2.03 px); niska korelacja przybrzeżna (0.000): **2**
- za mało ważnych pikseli po maskowaniu: **2**
- brak zbieżności: coarse shift outside plausible range: [-202.0, -173.0]: **2**
- brak zbieżności: coarse shift outside plausible range: [11.0, -247.0]: **2**
- brak zbieżności: coarse shift outside plausible range: [-196.0, 0.0]: **2**
- niska korelacja przybrzeżna (0.030): **1**
- niska korelacja przybrzeżna (0.178); zimne anomalie w pasie przybrzeżnym (6.7%): **1**
- reszta dx=+14.22 m, dy=+15.59 m (0.70 px); niska korelacja przybrzeżna (0.111): **1**
- reszta dx=-43.15 m, dy=-13.72 m (1.51 px); niska korelacja przybrzeżna (0.009): **1**
- reszta dx=+10.62 m, dy=-15.64 m (0.63 px); niska korelacja przybrzeżna (0.314): **1**
- reszta dx=+15.39 m, dy=+2.49 m (0.52 px): **1**
- reszta dx=-15.00 m, dy=+8.69 m (0.58 px); niska korelacja przybrzeżna (0.230): **1**
- reszta dx=+14.98 m, dy=+3.97 m (0.52 px); niska korelacja przybrzeżna (0.014): **1**

## Metadane geometrii EnMAP

Podsumowano XML dla 143 nocnych produktów L1C; 0 rekordów błędu/braku XML. Pola geometryczne: accuracy (143), digitalElevationModelDatabaseAccuracy (143), mapProjection (143), numPointsDiscardedGCP (143), numPointsGCP (143), positionAccuracy (143), projection (143), referenceImageDatabaseAccuracy (143), velocityAccuracy (143). Przykładowe deklaracje dokładności: accuracy=0.01; digitalElevationModelDatabaseAccuracy=6; positionAccuracy=10.0; referenceImageDatabaseAccuracy=10; velocityAccuracy=0.01.

## Testy EnMAP

- Wyniki EnMAP ogółem: **173**.
- Metoda nocna SWIR używa osobno pasm EnMAP ~1600 nm/Landsat B6 i ~2200 nm/Landsat B7.
- Test VNIR używa pikseli jasnych w pobliżu czterech stałych lokalizacji; współrzędne są orientacyjne, więc wyniki należy traktować jako kontrolę eksperymentalną, nie geodezyjny ground truth.

| Zbiór | OK | Porażka |
|---|---:|---:|
| EnMAP dzienny | 105 | 65 |
| EnMAP nocny SWIR | 0 | 2 |
| EnMAP nocny VNIR | 0 | 1 |

## Wnioski dla EnMAP

- Nocny EnMAP: 0/3 testów zakończyło się statusem ok; brak potwierdzonego przesunięcia. Przyczyny porażek: brak zbieżności SWIR: coarse shift outside plausible range: [-368.0, -144.0] (1); brak zbieżności SWIR: coarse shift outside plausible range: [-386.0, -22.0] (1); za mało wykrytych świateł (1/4); brak wiarygodnego przesunięcia (1).
- Dzienny EnMAP: 105/170 scen uzyskało status ok; odrzucane sceny wymagają osobnej kontroli i nie należy stosować dla nich przesunięcia jako zatwierdzonej korekty.
- Metadane XML zawierają deklaracje geometrii i dokładności, ale same w sobie nie potwierdzają zgodności pikselowej; ocenę rejestracji oparto na wynikach testów SWIR/VNIR i statusach scen.
