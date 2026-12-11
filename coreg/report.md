# Raport koregistracji

## Podsumowanie

- Liczba scen: **962**
- Sukcesy: **317**
- Porażki: **241**
- Korekta systematyczna: **404**

| Zbiór | Liczba | OK | Systematyczna | Porażka |
|---|---:|---:|---:|---:|
| Landsat nocny | 495 | 91 | 404 | 0 |
| EnMAP dzienny | 316 | 193 | 0 | 123 |
| EnMAP nocny SWIR | 114 | 32 | 0 | 82 |
| EnMAP nocny VNIR | 37 | 1 | 0 | 36 |

## Rozkład przesunięć (wyłącznie status=ok)

| Zbiór | n | mediana dx [m] | średnia dx [m] | std dx [m] | mediana dy [m] | średnia dy [m] | std dy [m] |
|---|---:|---:|---:|---:|---:|---:|---:|
| Landsat nocny | 91 | -9.142 | -10.313 | 8.699 | -21.308 | -20.111 | 13.448 |
| EnMAP dzienny | 193 | 0.087 | 0.552 | 8.917 | 7.035 | 8.876 | 17.618 |
| EnMAP nocny SWIR | 32 | 19.500 | 74.484 | 164.754 | -54.750 | -38.719 | 44.805 |
| EnMAP nocny VNIR | 1 | -180.498 | -180.498 | nan | 327.255 | 327.255 | nan |


| Oś | mediana [m] | średnia [m] | std [m] | min [m] | max [m] |
|---|---:|---:|---:|---:|---:|
| dx | -3.066 | 4.325 | 58.392 | -180.498 | 550.500 |
| dy | 0.654 | -3.246 | 32.890 | -100.500 | 327.255 |

## Wyniki testu lokalnego

Wykonano test dla 8 scen w 20 oknach (mediana rozstępu: 0.326 px, maks.: 0.673 px; 6/8 scen poniżej 0.5 px).

## Porażki i przyczyny

- niska reliability lub za mało wspólnych pikseli: **105**
- za mało wykrytych świateł (1/4); brak wiarygodnego przesunięcia: **9**
- brak zbieżności: coarse shift outside plausible range: [-202.0, -173.0]: **4**
- brak zbieżności: coarse shift outside plausible range: [11.0, -247.0]: **4**
- brak zbieżności: coarse shift outside plausible range: [-196.0, 0.0]: **4**
- za mało wykrytych świateł (0/4); brak wiarygodnego przesunięcia: **3**
- brak zbieżności: coarse shift outside plausible range: [-245.0, -356.0]: **2**
- brak zbieżności: coarse shift outside plausible range: [-137.0, 0.0]: **2**
- brak zbieżności: coarse shift outside plausible range: [-305.0, 206.0]: **2**
- korelacja 0.17; IoU 0.03->0.06; kafle z lawą: 1/2: **2**
- korelacja 0.01; IoU 0.22->0.06; przesunięcie 163.7 px; kafle z lawą: 1/2: **2**
- korelacja 0.01; IoU 0.20->0.01; przesunięcie 194.9 px; kafle z lawą: 1/2: **2**
- korelacja 0.02; IoU 0.20->0.05; przesunięcie 244.2 px; kafle z lawą: 1/2: **2**
- korelacja 0.43; IoU 0.21->0.19; kafle z lawą: 1/2: **2**
- korelacja 0.28; IoU 0.25->0.04; przesunięcie 189.5 px; kafle z lawą: 1/2: **2**
- korelacja 0.07; IoU 0.21->0.18; kafle z lawą: 1/2: **2**
- korelacja 0.06; IoU 0.03->0.03; kafle z lawą: 1/2: **2**
- korelacja 0.26; IoU 0.10->0.14; kafle z lawą: 1/2: **2**
- korelacja 0.06; IoU 0.22->0.07; przesunięcie 132.5 px; kafle z lawą: 1/2: **2**
- korelacja 0.72; IoU 0.21->0.18; kafle z lawą: 2/2: **2**

## Metadane geometrii EnMAP

Podsumowano XML dla 143 nocnych produktów L1C; 0 rekordów błędu/braku XML. Pola geometryczne: accuracy (143), digitalElevationModelDatabaseAccuracy (143), mapProjection (143), numPointsDiscardedGCP (143), numPointsGCP (143), positionAccuracy (143), projection (143), referenceImageDatabaseAccuracy (143), velocityAccuracy (143). Przykładowe deklaracje dokładności: accuracy=0.01; digitalElevationModelDatabaseAccuracy=6; positionAccuracy=10.0; referenceImageDatabaseAccuracy=10; velocityAccuracy=0.01.

## Testy EnMAP

- Wyniki EnMAP ogółem: **467**.
- Metoda nocna SWIR używa osobno pasm EnMAP ~1600 nm/Landsat B6 i ~2200 nm/Landsat B7.
- Test VNIR używa pikseli jasnych w pobliżu czterech stałych lokalizacji; współrzędne są orientacyjne, więc wyniki należy traktować jako kontrolę eksperymentalną, nie geodezyjny ground truth.

| Zbiór | OK | Porażka |
|---|---:|---:|
| EnMAP dzienny | 193 | 123 |
| EnMAP nocny SWIR | 32 | 82 |
| EnMAP nocny VNIR | 1 | 36 |

## Wnioski dla EnMAP

- Nocny EnMAP: 33/151 testów zakończyło się statusem ok; brak potwierdzonego przesunięcia. Przyczyny porażek: za mało wykrytych świateł (1/4); brak wiarygodnego przesunięcia (9); za mało wykrytych świateł (0/4); brak wiarygodnego przesunięcia (3); korelacja 0.17; IoU 0.03->0.06; kafle z lawą: 1/2 (2); korelacja 0.01; IoU 0.22->0.06; przesunięcie 163.7 px; kafle z lawą: 1/2 (2); korelacja 0.01; IoU 0.20->0.01; przesunięcie 194.9 px; kafle z lawą: 1/2 (2); korelacja 0.02; IoU 0.20->0.05; przesunięcie 244.2 px; kafle z lawą: 1/2 (2); korelacja 0.43; IoU 0.21->0.19; kafle z lawą: 1/2 (2); korelacja 0.28; IoU 0.25->0.04; przesunięcie 189.5 px; kafle z lawą: 1/2 (2); korelacja 0.07; IoU 0.21->0.18; kafle z lawą: 1/2 (2); korelacja 0.06; IoU 0.03->0.03; kafle z lawą: 1/2 (2); korelacja 0.26; IoU 0.10->0.14; kafle z lawą: 1/2 (2); korelacja 0.06; IoU 0.22->0.07; przesunięcie 132.5 px; kafle z lawą: 1/2 (2); korelacja 0.72; IoU 0.21->0.18; kafle z lawą: 2/2 (2); korelacja 0.19; IoU 0.15->0.13; kafle z lawą: 1/2 (2); korelacja 0.28; IoU 0.04->0.05; kafle z lawą: 2/2 (2); IoU 0.35->0.32; kafle z lawą: 2/2 (2); korelacja 0.65; IoU 0.11->0.12; kafle z lawą: 1/2 (2); korelacja 0.47; IoU 0.42->0.17; przesunięcie 22.6 px; kafle z lawą: 1/2 (2); korelacja 0.01; IoU 0.25->0.05; przesunięcie 185.9 px; kafle z lawą: 1/2 (2); IoU 0.88->0.82; kafle z lawą: 1/2 (2); IoU 0.43->0.38; kafle z lawą: 1/2 (2); korelacja 0.03; IoU 0.17->0.03; przesunięcie 86.7 px; kafle z lawą: 1/2 (2); korelacja 0.01; IoU 0.26->0.01; przesunięcie 208.4 px; kafle z lawą: 1/2 (2); korelacja 0.05; IoU 0.09->0.09; kafle z lawą: 1/2 (2); korelacja 0.07; IoU 0.17->0.16; kafle z lawą: 1/2 (2); korelacja 0.11; IoU 0.08->0.10; kafle z lawą: 1/2 (2); korelacja 0.01; IoU 0.25->0.07; przesunięcie 143.4 px; kafle z lawą: 1/2 (2); korelacja 0.54; IoU 0.23->0.26; kafle z lawą: 2/2 (2); korelacja 0.01; IoU 0.25->0.07; przesunięcie 184.6 px; kafle z lawą: 1/2 (2); korelacja 0.66; IoU 0.20->0.25; kafle z lawą: 1/2 (2); korelacja 0.02; IoU 0.24->0.01; przesunięcie 285.3 px; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.23->0.05; przesunięcie 161.2 px; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.24->0.02; przesunięcie 230.4 px; kafle z lawą: 1/1 (1); korelacja 0.44; IoU 0.08->0.09; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.20->0.05; przesunięcie 132.7 px; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.13->0.04; przesunięcie 129.2 px; kafle z lawą: 1/1 (1); korelacja 0.27; IoU 0.28->0.28; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.25->0.01; przesunięcie 278.0 px; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.24->0.06; przesunięcie 211.5 px; kafle z lawą: 1/1 (1); korelacja 0.04; IoU 0.23->0.21; kafle z lawą: 1/1 (1); korelacja 0.02; IoU 0.24->0.07; przesunięcie 146.3 px; kafle z lawą: 1/1 (1); korelacja 0.02; IoU 0.25->0.01; przesunięcie 272.5 px; kafle z lawą: 1/1 (1); korelacja 0.02; IoU 0.22->0.01; przesunięcie 283.0 px; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.27->0.05; przesunięcie 219.2 px; kafle z lawą: 1/1 (1); IoU 0.30->0.30; kafle z lawą: 1/1 (1); korelacja 0.55; IoU 0.36->0.31; przesunięcie 92.3 px; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.24->0.03; przesunięcie 301.5 px; kafle z lawą: 1/1 (1); IoU 0.53->0.46; przesunięcie 99.0 px; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.23->0.02; przesunięcie 247.2 px; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.25->0.06; przesunięcie 174.9 px; kafle z lawą: 1/1 (1); korelacja 0.02; IoU 0.21->0.21; kafle z lawą: 1/1 (1); korelacja 0.02; IoU 0.23->0.00; przesunięcie 304.0 px; kafle z lawą: 1/1 (1); korelacja 0.15; IoU 0.17->0.16; kafle z lawą: 1/1 (1); korelacja 0.02; IoU 0.25->0.02; przesunięcie 273.9 px; kafle z lawą: 1/1 (1); korelacja 0.26; IoU 0.09->0.09; kafle z lawą: 1/1 (1); korelacja 0.01; IoU 0.20->0.02; przesunięcie 265.7 px; kafle z lawą: 1/1 (1); 3/4 controls; spread=7.01 px; median local contrast=42.21; controls=Svartsengi, Blue Lagoon, Grindavik (1); 4/4 controls; spread=11.10 px; median local contrast=39.83; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 3/4 controls; spread=9.28 px; median local contrast=4451; controls=Svartsengi, Blue Lagoon, Grindavik (1); 4/4 controls; spread=9.15 px; median local contrast=8190; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=9.95 px; median local contrast=9809; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=14.06 px; median local contrast=4643; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=8.09 px; median local contrast=445.1; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=13.38 px; median local contrast=8045; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=6.62 px; median local contrast=7227; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=16.47 px; median local contrast=9926; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=5.04 px; median local contrast=7336; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 3/4 controls; spread=18.32 px; median local contrast=9879; controls=Svartsengi, Blue Lagoon, Vogar (1); 4/4 controls; spread=10.38 px; median local contrast=9482; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=6.66 px; median local contrast=8195; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=17.82 px; median local contrast=7653; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=10.65 px; median local contrast=94.55; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=5.19 px; median local contrast=1.058e+04; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=13.42 px; median local contrast=24.08; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=13.01 px; median local contrast=26.39; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=17.17 px; median local contrast=8294; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=7.69 px; median local contrast=8035; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=8.20 px; median local contrast=9783; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=16.09 px; median local contrast=5605; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1); 4/4 controls; spread=8.06 px; median local contrast=7396; controls=Svartsengi, Blue Lagoon, Grindavik, Vogar (1).
- Dzienny EnMAP: 193/316 scen uzyskało status ok; odrzucane sceny wymagają osobnej kontroli i nie należy stosować dla nich przesunięcia jako zatwierdzonej korekty.
- Metadane XML zawierają deklaracje geometrii i dokładności, ale same w sobie nie potwierdzają zgodności pikselowej; ocenę rejestracji oparto na wynikach testów SWIR/VNIR i statusach scen.
