# Changelog

## [19.0.1.4.1] - 2026-12-08

### Fixed
- „Бройки (изч.)“ при пръти в метри: лотът на пръта (напр. „6000“ на армировката) няма
  ширина, а само дължина на пръта (`bar_length_mm` от разкроя) — бройките стояха 0 и в реда
  на покупката, и в хода. Сега в метри важи ширината, а без нея — дължината на пръта
  (P00288: 1 бъндъл = 54 м ÷ 6 м = 9 бр.). Любо 08.12. Без миграция.

## 19.0.1.4.0 (2026-12-08)

### Changed
- `po_split` lots: a NEW purchase line keeps the procured quantity (the
  shortfall after free stock / open purchases, see
  `stock_move_forced_lot_multi` 19.0.4.6.0) instead of being SET to the lot
  total area. Merging into an existing line accumulates, capped by the lot
  total area (an existing line above the cap is not reduced) — only when the
  area comes from usage records of every lot; on the `final_quantity`
  fallback (counts fewer pieces) there is no cap. Before, every
  purchase of the lot was forced to the whole lot (Teolino dev19, 08.12,
  S26-003564-2 → P00160).

### Added
- Tests `tests/test_po_split_procurement.py` (4): one line with the lot and
  no line without lot for a pick without LogiKal position, new line = the
  procured quantity, merge capped by the usage lot total, no cap on the
  `final_quantity` fallback.

## 19.0.1.3.0 (2026-11-14)

### Added
- Port of 18.0.1.3.0: `stock.move.lot_pcs_qty` "Pieces (calc.)" — pieces by
  the size of the lots (m² over the area of one piece, m over the bar
  length, 2 decimals, not rounded), shown after Demand on the receipt's
  Operations tab (Teolino, TG 174900).

### Changed (19)
- UoM family by common reference (`_uom_is_related`) instead of
  `category_id`; the picking list is `move_ids`
  (`move_ids_without_package` is gone).

## 19.0.1.2.0 (2026-10-18)

### Changed
- Port to Odoo 19, functionally equal to 18.0.1.2.0.
- `uom.category` no longer exists: UoM compatibility is checked with
  `uom.uom._has_common_reference()` (shared reference unit) instead of
  comparing `category_id`. In 19 `_compute_quantity` does not raise on
  incompatible units, so the check is done before every conversion.
- Square meter is looked up by the 19 XML ID `uom.product_uom_square_meter`
  (18: `uom.uom_square_meter`, kept as fallback).
- `purchase.order.line.product_uom` -> `product_uom_id`.
- Lot form: `product_uom_qty` is placed after the on-hand quantity row
  (19 wraps `product_qty` in an unlabeled div inside `inventory_group`).
- `_po_split_total_area` returns `None` when `stock.lot.po_split` is not
  available (provided by `stock_move_forced_lot_multi`).

### Added
- Tests for pieces calculation (m², m, related and unrelated UoM) and the
  `po_split` total area helper.

## 18.0.1.2.0

- `po_split` lots: PO line quantity is SET to the lot total area (new line
  and update of an existing line) instead of being accumulated.

## 18.0.1.1.0 (2026-04-14)

### Changed
- Move `width / height / thickness` out of the main two-column group into a
  dedicated single-column group `dimension_group` (string "Dimensions"),
  rendered after `main_group`. Prevents visual duplication next to Property
  fields that carry similar labels ("Leaf Width (mm)" etc.).

## 18.0.1.0.0

- Initial release: dimensions (width/height/thickness) and pieces calculation
  for PO lines using forced lots.
