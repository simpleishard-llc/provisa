# ProvisaGraph: the one 2D graph component (REQ-2239)

Every 2D model diagram (the ERD, the ontology graph's lane diagram, product lineage and the
Lineage page) is drawn by `ProvisaGraph`. It is the only code that imports cytoscape or a cytoscape
extension (`src/components/__tests__/graphGuard.test.ts` holds this). Two kinds keep their own
look and are exempt by rule (amended 2026-11-27): the network graph (the Cypher and SPARQL
explorers, `components/graph/`, after Neo4j Browser) and the 3D view (a three.js scene). Text
diagrams (mermaid in Analyze) are not graph views.

## What a view passes

- `nodes`: `{ id, type, name, kind?, parent?, lines?, status?, withdrawn?, data? }`. `type` is a key of
  `NODE_TYPES` (tokens.ts). `lines` is a body under the name (an ERD table's columns); a line may
  be `key` (shown at detail "key"). `kind: "more"` is a fold node standing for nodes not drawn
  ("+N columns"); clicking it is the view's `onMore`.
- `edges`: `{ id, source, target, label?, arrow?, dashed?, tone?, data? }`.
- `groups`: `{ id, label, description?, collapsed? }`.
- `boxes`, `onToggleBox`: the nodes that stand for others (REQ-2459, the ERD's entities), each
  `{ id, name, expanded }`: a node while collapsed, a group round its members while expanded.
- `preset`: `"layered"` (ELK layered, groups packed), `"lanes"` (fixed lanes left to right,
  sorted and placed by the component, no layout library), `"flow"` (ELK layered left to right,
  lineage's and a role's inheritance graph's; its lines are bezier unless the view's `options`
  route them `taxi`, as the role graph's are), or `"force"` (fCoSE).
- `commands`: the view's own commands, at the end of the controls (lineage: expand all, collapse
  all, enlarge).

A view sets no colour, shape, size, font or control of its own. `data` carries the view's own
identifiers (a table id, a relationship id) back to it on a click; it is never styled.

## Tokens (tokens.ts), taken from the detail cards

The detail cards (DetailCard, the application's collapsible) are a 1px border in Mantine
`gray-3` / `dark-4`, `radius sm`, a heading in `font-size sm` weight 500, a filled body in `gray-0`
/ `dark-6`. The graph takes the same values; colours are Mantine's own (DEFAULT_THEME) and the
brand scale (theme.ts).

| Token | Light | Dark |
|---|---|---|
| canvas | `gray-0` | `dark-7` |
| node fill | white | `dark-6` |
| node border | `gray-4` | `dark-4` |
| node radius | 4px (`radius sm`) | 4px |
| node shadow | 1px under-glow at 6% black (`shadow xs`, as cytoscape draws it) | 12% black |
| text | `gray-9` | `dark-0` |
| text, second line | `gray-6` | `dark-2` |
| edge | `gray-5` | `dark-3` |
| accent (hover, selection, focus) | brand-6 | brand-4 |

Sizes (REQ-2239, amended 2026-11-28, THE SHARED NODE STYLE IS COMPACT: a node spends its space on
its content, not on decoration): a box is as wide as its text needs, from 64px up to 240px
(model.ts `boxWidth`, `NODE_MAX_WIDTH`); text past that is ellipsised, never wrapped, and the box
never grows for it. A box with its name only is 24px tall; each body row adds 11px under the name's
14px row, with 5px above and below and 2px between the name and the body (`SIZE`, `nodeHeight`).
The name is 11px, weight 600; body rows 9.5px monospace. Edges are 1px. Group label 10px uppercase,
weight 700.

## Nodes

- One shape (save the junction's diamond, below): a rounded rectangle, radius 4, a 1px border.
- A thin band on its leading (left) edge, 3px wide, in the type's colour (`NODE_TYPES`), Mantine's
  shade 6 of the type's hue unless a darker or lighter shade sets it apart. Each node role has its
  own colour across every kind of graph (REQ-2239, amended 2026-11-27): two types share a colour
  only when they are one concept under two names (`SAME_CONCEPT`: domain and group, term and
  concept, column and its fold node, a table and a field outside the model). The 3D ontology graph
  and the ontology sidebar's legend draw the same colours.
- No icon and no type row: the band's colour (and the legend) says the type. The name is the bold
  first row; the body (`lines`) is the rows under it, small, monospace and tight, all from 6px past
  the band (`TEXT_LEFT`). Cytoscape draws one font per label, so a box with a body draws its text
  as one SVG image over its fill (stylesheet.ts `cardImage`) and its cytoscape label is empty. A
  box with its name only draws the name as its cytoscape label, in the same place and font, so a
  graph of such boxes (the ontology's lanes) builds no image per box (REQ-2368). Every node's name
  is drawn only at `SIZE.minLabel` screen pixels or more: zoomed out further, the boxes are drawn
  without text. A name or row
  wider than the box's room is cut with an ellipsis (model.ts `ellipsise`); the default hover card
  shows the whole name and every row cut short (`clipped`).
- A fold node (`kind: "more"`) is the same box, dashed, with no band, its name centred and muted.
- **The one exception: a junction is a diamond** (REQ-2239, amended 2026-11-11, A JUNCTION IS A
  DIAMOND). A junction table (an associative table that exists to connect others, REQ-1588) is
  drawn as Chen's relationship diamond, the form readers know from ER and UML. It keeps its band's
  colour (grape: the border, and the fill a tint of it), its name centred (no icon, no type row), no
  body, and its legs, drawn as every edge is. It is `NODE_TYPES.junction.shape`; the stylesheet's only diamond rule
  is `node[shape = "diamond"]`, and no other type may take a shape. The ERD marks a junction from
  erd-model's `erd-junction` tag. The diamond is 140 × 56, has no under-glow (cytoscape draws none
  for a diamond), and its selection is its border at 2.5px with no halo. The legend draws its
  swatch as a small diamond.
- A term's status: draft italic, deprecated at 55% opacity, retired at 35%.
- A withdrawn table (`withdrawn`, REQ-1921) keeps its box with its border dashed; its lines are
  dashed too.
- What a node is to an entity (`standing`, REQ-2459, amended 2026-12-24). A `source`, whose rows
  feed the entity, is solid: filled with its type's colour at 30% inside a 1.5px border of it, its
  band kept. A `reference`, which only refers to the entity, is an outline: a 1px border in its
  type's colour on the canvas's own (so a line behind it does not cross its name), no band, no
  under-glow, its lines dashed. Fill, border weight and band
  tell the two apart without color. The view decides which is which, from the entity's confirmed
  sources.

## Edges

- One weight (1px), one curve (bezier). A view's reader may route an ERD's lines orthogonally
  (taxi); nothing else changes.
- Arrowheads only where direction means something: `arrow: "target" | "source" | "both"`
  (ontology relationships, lineage, an ERD's cardinality). The default is none.
- `dashed`: pending or indirect (a line to a collapsed group, a line to a fold node, a line of a
  withdrawn relationship, a line of a table that only refers to an entity).
- One colour: every edge of every view, an ERD's included (its cardinality arrows kept), is the
  edge token; only hover, selection and a search match light it in the accent.
- Lines whose direction carries meaning (the lane diagram's term links, lineage, ontology
  relationships) are solid with arrows; dashed means pending or indirect, never direction.
- A label is 9px, on a canvas-coloured backing, never rotated.

## Groups

Dashed, lightly tinted boxes: a 1.5px dashed border in the group's hue at 55%, a 6% fill of the
hue, the label uppercase on the top border, on a canvas-coloured backing. The hue is derived from
the group's id (one hue per domain, everywhere). A collapsed group keeps its box, empty, at its
least size; lines to its members end on it, dashed. Under the lanes preset each lane is boxed and
titled the same way.

A box that stands for other nodes (`boxes`, REQ-2459) has a control of its own on its right edge
(`BoxToggles.tsx`): a 16px round button, `+` to expand it and `−` to collapse it, named for what it
does and reached by the keyboard. A click on the box itself opens its detail and never expands it.
Expanded, it is drawn as a group is, in its type's colour.

A group's box is at least as wide as its title, with 8px clear of the rounded corners each side
(`groupMinWidth`; REQ-2239, amended 2026-11-28). ELK is given that width as the group's least
width, its nodes centred across it (`groupSizeOptions`), and the drawn box takes the same width
(`min-width`), widened evenly round its nodes, so a title never runs past its box's sides and a
neighbour never touches the box.

## Canvas

- A plain canvas in the canvas token: no dot grid (maintainer, 2026-11-11).
- How a graph opens, and Reset view, fit by the diagram's drawn extent, below the legend
  (`fitClear`). The opening zoom is held between 0.6 (`GRAPH_READABLE_ZOOM`) and 1.0
  (`GRAPH_OPENING_MAX_ZOOM`, natural size; REQ-2239, amended 2026-11-28). A diagram that would fit
  larger than natural size opens at natural size, centred: a small graph is never magnified, and
  the reader zooms in by hand. One that fits between 0.6 and 1.0 opens fitted. A bigger diagram is
  drawn at the readable zoom from its top (and, wider than the canvas, its left) and scrolls: the wheel scrolls it down, Shift with
  the wheel or a trackpad's sideways swipe across (at its end the page scrolls); a pinch or the
  wheel with Ctrl or Cmd held zooms about the pointer.
- A page's own diagram (the ERD of the Tables, Views, Relationships, Schema and Entities pages, and
  the Ontology page's graph) is given `remember`, the name its view is remembered as. It opens as
  the fit control shows it (`fitWhole`), or in the view its reader left this drawing in
  (`viewMemory.ts`): the zoom, and the canvas's centre as an offset from the node nearest it, so a
  canvas of another size, whose groups may be packed otherwise, shows the same node. Only a view the reader made is remembered (a zoom, a scroll, a
  drag of the canvas, the fit control), per viewer in the browser, with what was drawn: another
  drawing (a filter, a changed model, a saved layout) opens whole. Reset view is the whole, and
  forgets. An item focused when the view was left is marked again without moving the view; any other
  is brought into view. The Ontology page's 3D graph remembers its camera the same way
  (`graph3d/useCameraMemory.ts`). Any other graph opens by `fitClear` every time.
- A graph's focus is the node it is about, given as `opensOn`. A term's graph has its term as
  focus. A graph with a focus opens at the fit's zoom and is then moved so the focus is in view.
  Reset view does the same. `showFocus` makes the move and `focusShift` is its rule (REQ-2239).
  The rule works per axis and then on both together:
  1. Along an axis on which the diagram fits the canvas, the diagram does not move. Along one it
     runs past, it moves no further than it can scroll.
  2. The move keeps the focus inside the canvas, with the fit's margin round it and below the
     legend. A focus larger than the canvas is held at the canvas's start.
  3. Among such moves, the chosen one shows the most nodes the focus joins directly. A node
     counts only when it is shown whole, across and down.
  4. Among those that tie, the chosen one is the least move from the fit.

  A diagram that fits opens as fitted. So does a graph with no focus, or with a focus it does not
  draw.
- The fit control fits the entire image, below the legend, however small that makes it
  (`fitWhole`; REQ-2239, FIT MEANS THE WHOLE IMAGE): neither the readable floor nor the
  natural-size cap is applied.
- A resize keeps the view's mode (REQ-2277): a graph opened whole is fitted whole again at no
  more than natural size; one fitted by the fit control is fitted whole again unbounded.
- A graph being laid out says so (REQ-2239, amended, A GRAPH BEING LAID OUT SAYS SO): from the
  moment a layout starts (on open, and on any change of what is drawn or how: preset, filter,
  depth, saved places, Reset view's relayout) until every node has its place and the opening fit
  has run, the core's div is held hidden, so the frame of unplaced nodes stacked at one point is
  never painted, and the canvas shows the graph views' loader (ReadState's `Loader`) with
  `provisaGraph.layingOut`. The layout starts once that frame has been painted, so a placement
  that runs as one long task (a large lane diagram's) is seen to be under way. The controls and legend stay; the controls, downloads, the camera and
  a save act only on a placed drawing. A layout that throws as it starts, that fails after it
  started (ELK's answer rejected: `elkLayout.ts` says it as `layoutfail`), or whose placement
  throws once it answers, ends the laying out and is thrown to the page's error boundary. There
  is no time limit: a slow layout is not a failed one.
- The node cap (REQ-2368): a view that passes `capped` ({ kind, hint }) caps its graph at its kind's `GRAPH_NODE_CAPS`
  entry (`cap.ts`: erd 300, lineage 250, ontology2d 1500, ontology3d 600; measured, one table for
  every graph that adopts it). A graph holding more is not
  drawn and the library is not started: the header stays, and the canvas shows, in its middle, the
  view's `capped.hint(count, cap)`: how many it holds against the cap and the view's ways down (the
  ERD: select fewer domains, which opens the navbar's domain filter, or filter, which focuses the
  ERD's filter). A graph without `capped` is not capped.
- The hint (top-left) of a view whose wheel scrolls says so: `provisaGraph.hint`.
- Controls bottom-left, one vertical bar, always the same order: zoom in, zoom out, fit, full
  screen, download (SVG, PNG, JPEG, and JSON where the view gives it), then copy as text where
  the view gives it. Shown on hover or keyboard focus. Each control's tooltip is drawn in place
  (so it shows in full screen), on one line beside its button: an in-place Tip is as wide as its
  text (`max-content`, up to the tip's 340px), not as wide as the bar.
- The bar is the one stack every graph's canvas has, 2D and 3D (`CanvasControls.tsx`:
  `CanvasControls`, `CanvasButton`, `FullscreenButton`; `canvas-controls.css`). A 3D view
  (`profile3d/Stage3D.tsx`: the ontology graph and the table profile views) holds, in this order,
  Reset view, Rotate, Grid (where its scene draws a floor grid), full screen and download (image
  or a recorded turn, `ExportMenu.tsx`). Rotate and Grid are toggles: pressed (`aria-pressed`,
  the light variant) while on, read from and written to the view's remembered settings. What is
  drawn and how it is arranged stays in the view's toolbar; Rotate, Grid and Reset view are not
  toolbar buttons in 3D. A 3D view's legend stands beside the stack, not under it. The ontology
  explorer's lane diagram keeps its toolbar Reset view: it folds every table back as well as
  fitting, and forgets a remembered view; the stack's fit only fits the whole image (`fitWhole`).
- One legend, top-right (clear of the application's floating buttons at the bottom-right): the
  types drawn, each a band swatch, icon and name; then, where nodes have a `standing`, a source's
  solid box and a reference's outline with a dashed line.
- Top-left: what the view lays over the canvas (the ERD's tables new since a save), then the hint.
- One hover state: the node hovered and what it brings forward lit (accent), the rest faded to
  20%. What a node brings forward is its own lines and their ends, unless the view says more
  (the lane diagram's paths along the lanes).
- One selection state: a 2px accent border, a soft accent halo, and what the node brings forward lit
  as on hover. The node the graph is about (`opensOn`) is selected as the graph opens and lights
  nothing until it is hovered: it reaches most of the graph, whose lines would never be at rest.
- Focus (a view's named nodes): the selection's look, and fitted into view, never zoomed past 1.5.
- A filter (a view's matches): matches in accent, the rest dimmed to 15%.

## Layout presets

Spacing is tight (REQ-2239, amended 2026-11-28): the flow preset's nodes 20px apart, its layers at
least 72px (more where a line's label needs it, `layerGap`); the layered preset's 32px and 90px;
lanes 44px apart, a lane's nodes 8px; a group's box 16px round its nodes (ELK keeps that room and 30px
above for the title), and at least its title's width (`groupMinWidth`, under Groups).

- `layered`: ELK layered (`elkLayout.ts`, Provisa's adapter around elkjs, registered as
  `provisa-elk`), upward, groups laid out with their children; then nodes without edges
  placed in a grid under their group, groups packed to the pane's aspect, related nodes kept
  apart (the ERD's arrangement).
- `lanes` (REQ-2239, amended 2026-11-11; REQ-2174, EACH SIBLING TERM ON ITS OWN ROW): no layout
  library places the diagram. Every lane but the term (`beside`) lane is sorted left to right by a
  sort, not a search (`sortLanes`): the first lane keeps its order; each lane after it by the mean
  place of what its nodes join on their left, nodes tied on that key (the tables of one product, or
  of none) next to the one reaching the most of the same nodes two lanes on (tables sharing terms),
  ties in the order given (the sort reads those lanes spread evenly over the tallest one's height).
  Those lanes stand side by side, each as wide as its widest node (`placeLanes`). (Amended
  2026-11-12, COLUMNS ARE FIXED; TABLES, PRODUCTS AND TERMS ALIGN TO THEM.) The lane just left of the
  term lane (the columns) is placed first and is fixed: packed in its sorted order from the top,
  `NODE_GAP` between rows, a table's columns one contiguous run. Every other lane is aligned to it, as
  a rule of the preset and not of named lanes: a node sits at the midpoint of the top and bottom
  node it reaches in the fixed lane through the lanes between (a table its columns, a folded table
  its one more-columns node, a product its tables' columns). Nodes of one lane whose midpoints fall
  closer than the node gap keep their order and move apart by the least (the summed square of the
  moves). A node reaching nothing in the fixed lane pulls on nothing: it keeps its place in its
  lane's order, a node gap below the node before it (above the node after it when it is first); a
  lane where nothing reaches the fixed lane is packed from the top. The term lane is placed, not sorted
  (`placeRows`), scored by the angle of its lines to the columns (the lanes a fixed distance apart,
  the summed vertical run): a term bound to one column sits level with it; a term bound to several
  sits level with the median of them (two tied: fewer crossings, then the higher); the children of
  one parent, and a parent bound to no column with them, are a block on adjacent rows, in the order
  of their columns, placed where its lines' summed run is least. Units are placed one at a time,
  single-column terms first, then multi-column terms, then blocks, then terms bound to nothing
  (nearest the terms they link to, else below the rest); none takes a row another has taken, so a
  block moves round the terms already level. Every term has its own row, `NODE_GAP` apart. The
  lines between two terms (rank lines and the arcs laid over them) run beside the lane, on its
  right, as right-angled segments, never through a term's row (`besideRoutes`). Each such line's
  name is on its own run across from its node to its track, before the first track (`besideNames`).
  A node's runs leave its side one under another (`sidePorts`), those going up above those going
  down, so no line runs behind another's name; a node with more of them than its height takes is
  drawn taller. Other lines keep the generic edge label. Crossings that no placement removes are
  accepted. The same
  graph is always drawn the same way. Each lane's box bounds its own nodes (and the term lane's
  lines beside it and their names), its title above them, the boxes `LANE_GAP` apart. A lane may be
  in sections (`LanesOptions.sections`, REQ-2459): its nodes are sorted within their section, the
  sections in the order given, each titled over its first node.
- `flow` (REQ-2239, amended 2026-11-27: lineage works like the 2D ontology graph): ELK layered,
  left to right, the read order of lineage (`flow.ts`). A group's nodes are one column in the
  order the view gives (a relation's fields); every group is laid out, and what no line reaches (a
  group none of whose nodes has a line, a node with none) is then packed under the rest to the
  pane's shape, as the layered preset packs its orphans. Lineage draws an open relation as a group
  of its fields, a collapsed one as one node; a field's role (source, intermediate, result,
  command, native field, OpenLineage job, outside the model) is its node type; each line carries
  its transform as its label and is dashed where it is indirect (read through views not drawn, or
  reported by OpenLineage). A click on a group or a collapsed relation's node toggles it, a double
  click opens where the relation is defined (`onDoubleClick`); hovering a field lights everything
  upstream and downstream of it.
- `force`: fCoSE, each line asked to be as long as its name. Each name is then drawn on its own
  line, the place nearest its middle that is clear of every node, every other name and every other
  line (`names.ts`). Where one has no clear place, the nodes stand apart about their middle by the
  least that gives it one. After a drag the names are placed again and no node moves.

## Owned by the component

Cytoscape setup and extension registration, the stylesheet, the presets, the controls, the
legend, hover and selection, focus and filter marks, saved places (read and stand), group
collapse and resize, grid snap, orphan placement, and SVG/PNG/JPEG export.
