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

A new Ajustes group, "Diseño del packing", with nine settings. Embarques is already long, so the three picture
settings move into it; R-E39 says "Embarques" today and would change with your approval. Whoever may change
Embarques settings today may change these.

It works as every Ajustes group does: the list shows each setting with its value, a row opens its card, "Cambiar"
offers the values and "Original" goes back to the default.

```text
Tú:   /admin → Ajustes → Diseño del packing
Bot:  Diseño del packing. Toca uno para verlo o cambiarlo.
      • Logo del packing: imagen guardada
      • Cabecera del packing: imagen guardada
      • Firma del packing: imagen guardada
      • Tipo de letra: Mixta
      • Tamaño de letra: Normal
      • Tamaño del logo: Normal
      • Posición del logo: Izquierda
      • Tamaño de la firma: Normal
      • Posición de la firma: En su lugar
      [Volver]

Tú:   Tipo de letra
Bot:  Tipo de letra (original):
      Mixta
      [Cambiar]  [Ver PDF]  [Volver]

Tú:   [Cambiar] → [Tipo Times]
Bot:  Listo: Tipo de letra queda en Tipo Times. Vale para los PDF nuevos.
      [Ver PDF]  [Volver]
```

"Ver PDF" on these cards is new: no Ajustes card has an action like it today. The confirmation is a new text too.
Text ids are given when it is built.

## 2. Letra

| Setting         | Values                                       | Default |
| --------------- | -------------------------------------------- | ------- |
| Tipo de letra   | Mixta, Carlito, Tipo Arial, Tipo Times       | Mixta   |
| Tamaño de letra | Chica (90 %), Normal (100 %), Grande (110 %) | Normal  |

- **Mixta** is today's page: an Arial-like letter in the letterhead lines and the title, a Times-like one in the
  three texts at the foot, and Carlito everywhere else. The other three use one family for the whole page.
- Arial-like is Liberation Sans and Times-like is Liberation Serif. All three families are already on the server.
- The size applies to every text of the page. Text too wide for its place shrinks to fit, so a wider letter or
  Grande can print a long description smaller.
- The net and gross weight totals do **not** shrink today, and with Grande or Tipo Arial they would touch or overlap
  their labels. Building this also makes them shrink, checked with a six-digit total in every font.

## 3. Logo

| Setting           | Values                                       | Default   |
| ----------------- | -------------------------------------------- | --------- |
| Tamaño del logo   | Chico (60 %), Mediano (80 %), Normal (100 %) | Normal    |
| Posición del logo | Izquierda, Derecha                           | Izquierda |

- There is no size above 100 %: the line under the letterhead leaves no room, and moving it moves the whole page.
- A smaller logo's box keeps its bottom and its outer edge.
- With Derecha the logo mirrors to the right margin and the letterhead lines start at the left margin. Header art
  drawn around a logo on the left may then clash; check the sample.

## 4. Firma

| Setting              | Values                                         | Default     |
| -------------------- | ---------------------------------------------- | ----------- |
| Tamaño de la firma   | Chica (80 %), Normal (100 %), Grande (110 %)   | Normal      |
| Posición de la firma | En su lugar, Izquierda, Derecha, Arriba, Abajo | En su lugar |

- A position is one step of 3.5 mm from today's place, not a sum: Arriba after Izquierda leaves it only higher.
- The size grows and shrinks around the middle of its bottom edge.
- A bigger or moved signature can cover what is next to it: the weight totals above (Grande, Arriba) or the remarks
  to its left (Grande, Izquierda). A picture with a white background hides more than a transparent PNG.
- Derecha with Grande leaves a wide picture a few millimetres from the paper's edge, which some printers cut.

## 5. Pictures

Logo, Cabecera and Firma keep today's upload, texts (AD-606, AD-607) and limits: one PNG or JPEG, at most 3 MB and
4000 pixels a side. The header art has no size or position: it is fitted to the page, keeping its shape, from the
bottom edge.

## 6. Ver PDF

```text
Tú:   [Ver PDF]
Bot:  [packing-muestra.pdf]
      Muestra con datos inventados, con tu membrete, tus imágenes y el diseño actual.
      [Volver]
```

- One page with invented lines, names and a six-digit weight total. It is not an operation's document, is not saved
  in Drive and changes no record.
- A membrete of more than 4 lines gets the same answer as on a real list, and no sample.
- A choice applies to every PDF made after it. PDFs already made stay as they are (R-E23).
