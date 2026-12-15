# Mock-up: font, sizes and positions of the packing list, in /admin

Docs only; nothing is built. Question 24 in [owner-questions.md](owner-questions.md). It adds a few fixed choices to
the page of R-E38; there is no free layout editor. Every default is the page as it is drawn today.

The letterhead, logo, header art and signature are already yours to change:

| What                | Where today                                       |
| ------------------- | ------------------------------------------------- |
| Letterhead lines    | `/admin` → Mensajes → EM-301 (at most 4 lines)    |
| Logo                | `/admin` → Ajustes → Embarques → Logo del packing |
| Header art          | the same place, Cabecera del packing              |
| Signature and stamp | the same place, Firma del packing                 |

## 1. Where it lives

A new group in Ajustes, so Embarques does not grow longer. The three picture settings move into it.

```text
Tú:   /admin → Ajustes → Diseño del packing
Bot:  Diseño del packing list
      [Letra]  [Logo]  [Firma]  [Cabecera]  [Ver PDF]  [Volver]
```

WhatsApp shows the same six as a list. Whoever may change Embarques settings today may change these.

## 2. Letra

```text
Bot:  Letra
      • Tipo: Original
      • Tamaño: Original
      [Tipo]  [Tamaño]  [Volver]

Tú:   [Tipo]
Bot:  Elige la letra del packing list.
      [Original]  [Carlito]  [Tipo Arial]  [Tipo Times]  [Volver]

Tú:   [Tipo Times]
Bot:  Listo: Tipo queda en Tipo Times. Toca Ver PDF para revisarlo.
```

| Setting | Values                                         | Default  |
| ------- | ---------------------------------------------- | -------- |
| Tipo    | Original, Carlito, Tipo Arial, Tipo Times      | Original |
| Tamaño  | Chica (90 %), Original (100 %), Grande (110 %) | Original |

- **Original** is today's mix: Carlito in the table, an Arial-like letter in the letterhead and title, a Times-like
  one at the foot. The other three use one family for the whole page.
- Arial-like is Liberation Sans and Times-like is Liberation Serif. All three families are already on the server.
- The size applies to every text of the page. Text too wide for its place still shrinks to fit, as today, so a wider
  letter or Grande can print a long description smaller.

## 3. Logo

```text
Tú:   [Logo]
Bot:  Logo
      • Imagen: imagen guardada
      • Tamaño: Original
      • Posición: Izquierda
      [Imagen]  [Tamaño]  [Posición]  [Volver]
```

| Setting  | Values                                                                | Default   |
| -------- | --------------------------------------------------------------------- | --------- |
| Tamaño   | Chico (60 %), Mediano (80 %), Original (100 %)                        | Original  |
| Posición | Izquierda (letterhead on the right), Derecha (letterhead on the left) | Izquierda |

There is no size above 100 %: the line under the letterhead leaves no room, and moving it moves the whole page.

## 4. Firma

```text
Tú:   [Firma]
Bot:  Firma y sello
      • Imagen: imagen guardada
      • Tamaño: Original
      • Posición: Original
      [Imagen]  [Tamaño]  [Posición]  [Volver]

Tú:   [Posición]
Bot:  ¿Hacia dónde muevo la firma?
      [Original]  [Izquierda]  [Derecha]  [Arriba]  [Abajo]  [Volver]
```

| Setting  | Values                                                  | Default  |
| -------- | ------------------------------------------------------- | -------- |
| Tamaño   | Chica (80 %), Original (100 %), Grande (115 %)          | Original |
| Posición | Original, Izquierda, Derecha, Arriba, Abajo (7 mm each) | Original |

The position is one step from the original place, not a sum: Arriba after Izquierda leaves it only higher.

## 5. Cabecera

```text
Tú:   [Cabecera]
Bot:  Cabecera
      • Imagen: imagen guardada
      [Imagen]  [Volver]
```

The header art always fills the page from its bottom edge, so it has no size or position.

"Imagen" on each of the three is today's upload, with the same texts (AD-606, AD-607) and limits: one PNG or JPEG,
at most 3 MB and 4000 pixels a side.

## 6. Ver PDF

```text
Tú:   [Ver PDF]
Bot:  [packing-muestra.pdf]
      Muestra con datos inventados, con tu membrete, tus imágenes y el diseño actual.
      [Volver]
```

- One page with invented lines and names. It is not an operation's document, is not saved in Drive and changes no
  record.
- A choice applies to every PDF made after it. PDFs already made stay as they are (R-E23).
- Every list setting keeps today's "Original" button, which goes back to the default.
