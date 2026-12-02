# Physical copper construction

`resolve_physical_stackup(board)` reads native board data without changing it.
Import this helper and its result types from `eedesigncore`.

Check `result.status` before use:

| Status | Meaning |
| --- | --- |
| `valid` | The supported construction and required omission checks pass. |
| `missing_stackup` | The board has valid native layer references but no saved stackup. |
| `invalid` | Native references, construction, coverage, or content need correction or unsupported handling. |

`result.valid` is true only when diagnostics are empty.
A consumer can retain its old native-only behavior for `missing_stackup` where physical information is unnecessary.
It must not use that fallback for `invalid`.
Each diagnostic has `kind`, `path`, `message`, and `code`.
Kinds distinguish unsupported input, ambiguous evidence, and contradictory data.
The missing-stackup code is `missing_stackup`.

## Native and physical layers

Native copper remains an even, canonical sequence from F.Cu through B.Cu.
Native layer names, identifiers, counts, flips, and pad wildcard strings remain unchanged.
An empty copper layer remains physical unless the complete omission convention applies.

The supported odd convention requires all of these conditions:

- The bottom-most inner copper row has zero thickness in every sublayer.
- Every sublayer of the dielectric row immediately above it has zero thickness.
- Every other structural sublayer has positive finite thickness. The dielectric below remains unchanged.
- Native keepouts on the omitted slot cover all board material and forbid tracks and copper pours.
- No explicit copper or drill endpoint references the omitted slot.

`ZoneKeepout` booleans mean **allowed**. Use `tracks=False` and `copper_pour=False`.
Pads, vias, and footprints can remain allowed. The fixture uses `True` for these flags.
The helper does not require a keepout name, identifier convention, or new metadata.
Coverage uses polygon subtraction. Board cutouts are excluded from material.
Disconnected panel outlines need coverage on every material island. Panel rails are material too.

Coverage supports board-root straight edges, arcs, circles, polygons, and unrounded rectangles.
Footprint-owned outlines, rounded rectangles, curves, open chains, and branching endpoints return unsupported diagnostics.
Arc conversion reuses the existing native polygon conversion. It is a bounded polygon approximation.
Coverage does not establish native design-rule compliance.

Single-layer boards and multiple air gaps are outside this convention.
Zero thickness does not mean an air gap. The convention does not imply a symmetric stack.

## Returned fields and coordinates

`PhysicalStackup` contains:

| Field | Meaning |
| --- | --- |
| `native_copper_layers` | Original canonical names in native front-to-back order. |
| `physical_copper_layers` | Retained names in physical front-to-back order. |
| `omitted_copper_layers` | Recognized omitted native copper names. |
| `omitted_stackup_rows` | Names of the omitted dielectric and copper rows. |
| `material_intervals` | Positive structural sublayers with source indices and elevations. |
| `copper_intervals` | Existing `CopperDepthInterval` values for physical copper. |
| `structural_thickness_mm` | Sum of structural copper, core, and prepreg thicknesses. |
| `copper_layer_map` | Native-to-physical one-based copper sequence positions. |
| `diagnostics` | Conditions that prevent verified use. |

Each `PhysicalMaterialInterval` has `layer`, `layer_type`, `stackup_index`, `sublayer_index`, `bottom_mm`, and `top_mm`.
Indices refer to the original full stackup and each original sublayer list. They start at zero.
Each `PhysicalCopperLayerMapping` has `native_layer`, `native_position`, and `physical_position`.
Positions start at one. They are copper sequence positions, not KiCad layer identifiers.
The omitted copper row has `physical_position=None`.

The structural bottom is Z=0 mm. Positive Z points toward F.Cu.
Mask, paste, silk, and other nonstructural coatings are excluded.
The helper does not infer the finished mask envelope or compare it with general board thickness.
Consumers must explicitly translate this datum into their construction frame.
Invalid results are diagnostic evidence, not an authorization to build solids or deliver manufacturing data.

`result.copper_layers_for(names)` expands pad wildcards and shared `Inner` membership against physical copper.
It preserves physical order and rejects use of an invalid result.
It does not rewrite the source pad and does not prove that a connectivity-dependent annulus is present.

## Drills and regions

Through-hole barrels remain valid across an omitted copper slot.
Native endpoint legality and microvia adjacency remain native checks.
An endpoint on omitted copper is invalid, even if a through hole can cross that elevation.
The existing backdrill resolver accepts `copper_intervals` and skips the omitted layer for its next-layer calculation.
Its input surface bounds remain the caller's explicit choice.

Global omission differs from regional copper absence in rigid-flex designs.
This helper does not infer flex regions, carriers, or air gaps from missing copper.
A regional consumer must supply its established regional membership and retain global copper elevations.

## Source projection receipt

`standard_omitted_copper_projections(board)` returns source evidence for native circle, rectangle, and oval through-feature images on omitted copper.
The receipt contains `normalized_board_sha256` and `projections`.
The hash covers `Board.to_string()` encoded as UTF-8. It is not the original file hash.

Each projection carries its native layer, source path and optional UUID, pad or via kind, net, and pad number.
It also carries copper center and diameter, drill center and diameter, native drill span, and retained copper membership.
Coordinates use native board XY in millimeters. No export origin, axis reversal, unit conversion, or exporter rounding is applied.
A fabrication consumer must bind the original file hash and explicit export coordinate settings.
It must match all features and references before removing an omitted-layer image.
The receipt does not authorize removal of barrel or drill data.

Each projection also has `shape`, `size_mm`, and `angle_degrees` for native board-absolute copper geometry.
`diameter_mm` is the circle diameter, or None for a rectangle or oval.
`drill_shape`, `drill_size_mm`, and `drill_angle_degrees` describe round or oval holes.
The legacy `drill_diameter_mm` field remains the primary drill width.
`retained_geometry` contains per-layer `CopperProjectionGeometry` records with the resolved shape, center, size, and angle.
This includes native padstack differences between retained layers.

`circular_omitted_copper_projections(board)` retains the bounded circle-only contract.
It rejects noncircular copper or holes. The standard helper supports rectangles, ovals, and oval holes.
Both helpers reject custom or rounded/chamfered pads, non-through vias, and connectivity-dependent annulus removal.
It reuses existing padstack geometry, footprint placement, and via diameter calculations.
It is not a complete ODB++ writer or a complete manufacturing proof.

## Compatibility

Raw load and save preserve zero rows. Layer editing accepts only the recognized zero pattern with verified coverage and content.
A layer edit still returns a detached board and retains its existing stale-plan checks.
An edit that moves explicit copper into an omitted slot fails validation.
Ordinary even constructions retain their native and physical membership.
No existing flip or wildcard function changes meaning.

## Reconciled rigid-flex regions

`read_rigid_flex_supplement(board, document)` reads `rigid-flex/1` evidence.
It returns `RigidFlexSupplement`. Check `valid` or `status` before using its geometry.
Diagnostics provide `code`, `path`, and `message`. Invalid results contain no regions.
The reader checks the supplemental digest, accepted native digest, and current native reference.
It rejects stale evidence, unknown roles, missing or duplicate named areas, invalid thicknesses,
and shared copper that is not consecutive internal physical copper.
Zero coverlay or adhesive thickness is valid. Omitted native copper cannot be shared copper.

`RigidFlexRegion` holds the native UUID, name, role, outer ring, and hole rings.
The first native polygon is the outer ring. Remaining polygons are holes.
Coordinates remain in native board millimeters. Arc records remain arcs.
Returned rings are detached copies. This reader does not test ring intersections or infer region placement.
It does not assign colors, generate rules, write files, or infer engineering approval.
Via settings remain in the original document for the owning application to interpret.

`rigid_flex_native_reference(board, region_roles)` and `rigid_flex_fingerprint(value)`
retain the existing native evidence fields and canonical JSON hash.
These functions raise `ValueError` for unsupported evidence inputs.
The front and back coverlay and adhesive thicknesses remain separate in the typed result.

`inject_board` now returns `InjectedContent.uuid_map` with source-to-copy identifiers,
including nested items. The existing UUID generation functions populate this map.
No second identifier calculation or geometry matching occurs.
When regeneration is disabled, the map is empty and source identifiers remain unchanged.
`derive_uuids` and `generate_uuids` accept an optional output dictionary named `uuid_map`.
Their return values remain unchanged. Entries exist only for replaced identifiers.
Panel callers own unique destination region names and rule updates.

Nonplated holes with no copper flash do not produce omitted-copper projection entries.
The existing layer-specific flash calculation makes this decision from pad and drill geometry.
The operation retains the source hole and drill data. Nonplated pads that do flash copper remain unsupported and raise an error.
Invalid nonplated dimensions also raise an error. This does not authorize removal of nonplated drill features from manufacturing output.

Board-root circular Edge.Cuts outlines and cutouts use the existing full-circle arc conversion.
The shared conversion uses its existing 0.001 mm approximation tolerance for coverage polygons.
Even-odd containment retains circular cutouts as holes. Native circle objects and identifiers remain unchanged.
Zero-radius and nonfinite circles are rejected. Footprint-owned outlines remain unsupported.

## Shared planar region policy

### Drawing-layer construction evidence

`rigid-flex/2` selects construction from Edge.Cuts and one rigid drawing layer.
Set `supplemental.rigid_layer` to its canonical layer name, such as `User.24`.
Omit `supplemental.region_roles`, or supply an empty list. Keep the existing material and shared-copper fields.
Create the accepted reference with `rigid_flex_native_reference(board, rigid_layer="User.24")`.
Compute both fingerprints with `rigid_flex_fingerprint`, as for the earlier format.
This requires explicit reconciliation by the owning application. The reader never converts old evidence automatically.

The native reference includes exact geometric drawing records from Edge.Cuts and the selected rigid layer.
It also retains native stackup, board thickness, and copper-layer evidence.
Drawing order, UUIDs, stroke style, annotations, and regional keepouts do not affect the geometry reference.
Rule areas never supply construction geometry in this mode.
Changes to the selected boundary coordinates or stackup make the accepted evidence stale.
Separate electrical checks for omitted copper still apply. Moving a keepout needed for omitted-copper coverage can invalidate that safety check.

`read_rigid_flex_supplement` returns the selected layer in `RigidFlexSupplement.rigid_layer`.
Its `regions` tuple is empty in this mode. Consumers must select the drawing-layer path when `rigid_layer` is present.
Do not pass that empty tuple to `evaluate_planar_region_roles`, which implements the earlier rule-area policy.
Exact-curve consumers use `construction_drawings(board, layer="Edge.Cuts")` and the selected rigid layer.
Import `construction_drawings` from `eedesigncore`. It returns a tuple of detached native drawing objects.
It preserves arcs, coordinates, identifiers, order, and all layer memberships. It ignores annotations and zones.
It rejects missing geometry and footprint-owned shapes. The caller owns contour validation.
The evidence reference retains native arc coordinates without sampling.

`resolve_planar_regions(board, document)` clips rigid drawings to Edge.Cuts and assigns the remainder to flex.
It uses the existing contour conversion, integer polygon operations, hole handling, and curve tolerance.
The result has no synthetic rule-area records in `source_regions`.
Footprint-owned construction geometry is rejected. Open contours and unsupported geometric shapes are rejected during planar resolution.
Annotations on these layers do not define boundaries. No board or sidecar file is changed.

The earlier `rigid-flex/1` format retains its named-rule-area meaning and validation.
An earlier-format document with a `rigid_layer` field is rejected to prevent an ambiguous source selection.

### Rule-area construction evidence and direct layer selection

`resolve_planar_regions(board, document=None, *, rigid_layer=None)` returns `PlanarRegions`.
Its `outline`, `rigid`, and `flex` tuples contain `PlanarRegionPolygon` records.
Each polygon has `outer_ring` and `hole_rings` in native board XY millimeters, positive Y down.
Coordinates have no repeated closing point. Preserve the holes when creating SVG clip paths.
The outline is Edge.Cuts material with its cutouts and islands. It does not subtract drills.
Silkscreen callers use `outline`. Regional mask and paste callers use `rigid`.

With a supplement, validation delegates to `read_rigid_flex_supplement`.
Flex is the union of flex-role polygons clipped to the outline. Rigid is the outline minus flex.
Transition roles do not change material. Explicit rigid roles only check for overlap with clipped flex.
Positive-area rigid/flex overlap raises `ValueError`. Boundary contact is allowed.
Out-of-board overlap does not create material or cause an in-board conflict.
Panel carrier material present in Edge.Cuts and outside flex remains rigid.
The operation neither creates a carrier nor infers material outside Edge.Cuts.
Without a supplement or legacy layer, the caller explicitly selects an all-rigid outline.
With `rigid_layer`, closed drawings on that layer define rigid selection and the complement is flex.
Supply either the supplement or legacy layer. Neither source is silently substituted for the other.
Invalid evidence, malformed regional polygons, or unsupported outlines raise `ValueError`.

This document adapter uses the existing integer polygon engine and arc converter.
`curve_tolerance_mm` declares the existing 0.001 mm curve approximation tolerance.
The result retains exact validated source rings, arcs, roles, and identifiers in `source_regions`.
It does not modify native arcs or reconstruct analytic arcs from sampled output.

`evaluate_planar_region_roles(outline, regions, operations)` returns `(rigid, flex)`.
`regions` is a sequence of validated `RigidFlexRegion` records.
`PlanarRegionOperations[Geometry]` supplies `polygon(region)`, `union(shapes)`,
`intersection(left, right)`, `difference(left, right)`, and `has_area(shape)`.
This evaluator owns the same role decisions used by the document adapter.
The renderer supplies its existing exact-arc face operations. Original rings reach `polygon` unchanged.
The renderer owns its one-time native-Y-down to CAD-Y-up transform and face validation.
Transition polygons do not reach material operations. With no flex roles, the outline is rigid.
The evaluator does not open files or revalidate a consumer-supplied normalized role sequence.
Consumers obtain validated roles through the shared supplement reader.
The legacy renderer boundary path remains separate and does not require migration.


The public `resolve_physical_stackup(board)` also ignores annotations when checking outline coverage.
It uses the shared construction drawing selector only for that geometric check.
Electrical layer references and omitted-copper content checks inspect the original board, including nested annotations.
The supplement reader calls this same public resolver. Consumers need no private resolver or filtered board copy.
