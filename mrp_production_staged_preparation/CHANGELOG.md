# Changelog

All notable changes to this module will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [19.0.2.36.2] - 2026-12-10

### Променено — решение на Любо (10.12)
- „Първата операция“ е първата (по поредност, после id) операция С МАТЕРИАЛИ —
  ред на рецептата или суровина на МО-то върху нея. Празната не се брои: на
  рецепта 733 „L Engineering“ (seq 10, без редове) правеше всичките 20
  материала на Production ALU в M001998 „по-късни“ и ги изкарваше от Pick
  Components. Ред без операция пак е първата; няма ли операция с материали —
  всичко е първо.

## [19.0.2.36.1] - 2026-12-10

Любо (само dev19): отделни материали в съпоставката на труда (PML 19.0.8.0.358)
могат да преместят материал на по-късна операция — тогава той излиза от Pick
Components и от проверката за липси (ADR-0186). Да не изчезва тихо.

### Добавено
- Прозорецът за одобрение на разкроя изрежда материалите, които НЕ влизат в
  подготвителния трансфер (по-късна операция, без стъклото и без прътите на
  разкроя): поръчка, продукт, операция, количество, наличност (налично /
  очаква се / няма го). Само за сведение — нищо не спира, блокът го няма,
  когато списъкът е празен.
- Бележката в чатъра след ПфП („… остави N реда на по-късни операции …“)
  получава същата таблица (без поръчката).

### Поправено
- Прът от разкроя на по-късна операция — по прътите на ЦЕЛИЯ разкрой, не само
  по плана на МО-то. Разкроят е общ за партидата и планът на МО носи само
  прътите, на които то е собственик; в другото МО прътът оставаше на рафта и
  се изписваше оттам по дробното количество (мерено на копие, 26-003658-1:
  E 4060320-7021M в рецепта 734).

## [19.0.2.36.0] - 2026-12-10

Решение на Любо, #11228 (само dev19; od19 — по-късно, отделно).

### Решение (ADR-бележка)
- **Контекст.** Стъклото на монтажа (L Glazing на Installation) влизаше в
  Pick Components още при потвърждаване (правило Stock → Pre-Production MTO),
  а „Подготви за производство“ слагаше при него и обкова на остъкляването в
  цеха (L GlazingSF) — WH/PC/00158 при M001861–63. На пода на цеха тези
  материали нямат място.
- **Решение.** ПфП създава PC САМО за материалите на ПЪРВАТА операция; ред
  без операция = първата (както при отказа на ПфП, ADR-0186). Първа е
  приложимата операция на рецептата с най-малка поредност, после id
  (архивираната не се брои — на рецепти 23/24 „L WH“ е архивирана, първа е
  „Production PVC“). Материалите на по-късните операции се изписват направо
  от рафта (`lot_stock_id`, WH/Stock/Рафт), без пик; стъклото им е MTO от
  рафта и покупката се връзва направо към суровината. Без трансфер при
  планирането на монтажа.
- **Последствия.** Стъклото и обковът на по-късни операции не минават през
  буфера; за да се резервират, трябва да са на рафта (стъклото идва там с
  приемането Input → Рафт). Лот, който е на склад или на отворена покупка, не
  се купува наново (`stock_move_forced_lot_multi` 19.0.4.9.0). Заварените МО
  (M001861–63, PC/00158) не се оправят автоматично.

### Changed
- `_get_move_raw_values`: материал на по-късна операция на staged МО е от
  рафта във всяка фаза (и след „Подготви“, и при Update BoM, и при смяна на
  мястото на МО-то — `stock.move._compute_location_id` го държи там);
  обковът е `make_to_stock`, стъклото оставя начина на набавяне на ядрото.
- Правилото за стъклото от рафта: на клиента има две „Stock → Production
  (MTO)“ с еднакъв маршрут и поредност — на производството (6) и на ремонта
  (8). Ядрото в образа (`stock.move._adjust_procure_method`) вече предпочита
  правилото с типа операция на хода, т.е. на производството — код не се
  добавя; тестът го пази (чуждото правило е поставено ПРЕДИ, суровината пак
  взима 6).
- „Подготви“: кандидатите за PC са само материалите на първата операция.
  Изключение — прът от разкроя (свеж план или стари остатъци): пак минава
  през ПфП, иначе остатъкът му остава в буфера без консумация; казва се в
  чатъра. Движения, вече родени в буфера (заварени поръчки от снабдяването),
  пак получават пик — без него чакат вечно.
- Чатърът казва кои редове на по-късни операции са оставени на рафта;
  бележката „няма подготвителен трансфер“ назовава и причината „не са на
  първата операция“. Нови/сменени низове в `.pot` и `bg_BG.po`.

Мерено на копие на dev19 (pt_wf18_real), нови МО: клонинг на M001863
(рецепта 3374) — PC 34 реда → 26 (само Production ALU; 8-те реда стъкло
излизат), стъклото от Рафт по правило 6, 3 от 6 лота от склада; Практикер
(рецепта 23) — PC 19 → 17 (L GlazingSF излиза). Без миграция.

## [19.0.2.35.3] - 2026-12-09

### Fixed
- ПфП трансферът носеше един и същ материал на много редове (Любо през
  Клаудио, dev19: WH/PC/00131 — 142 реда за 67 продукта, логът „153 → 153“;
  WH/PC/00134 — 42 реда за 15 продукта). Три причини:
  1. mrp в 19 добави `production_group_id` към полетата, които делят
     сливането, а всяко МО има своя група;
  2. `fen_root_lot_id` (mrp_design_matrix_fenestration) е различен по
     позиция;
  3. сливането вървеше само при повече от един PC трансфер — сложеше ли
     ядрото всичко в един от началото, не тръгваше (и `date_deadline` не се
     изравняваше).
  Сега ПфП се слива винаги, а под ключа `staged_pfp_merge` трите полета не
  делят реда — само за това сливане; стандартните сливания и другите модули
  не се пипат. `forced_lot_ids` / `design_lot_id` пак делят: различни лотове
  остават на отделни редове. Слетият ред носи най-ранния срок и
  референциите на всички поръчки.
- Поръчка, чиито редове са слети в чужд ред на ПфП, пак вижда трансфера
  (`picking_ids`), а трансферът изрежда всички поръчки (`production_ids`) —
  по следата `staged_pick_move_id`, понеже ядрото на 19 гледа само групата.
  Без миграция.

## [19.0.2.35.2] - 2026-12-08

### Changed
- „Подготви за производство“ и „Откажи подготовката“ от списъка вече казват
  за всяка избрана поръчка защо не става: „вече е приключена“, „още не е
  планирана — първо я планирайте“, „вече е подготвена“, „поетапната
  подготовка не е включена за вида ѝ операция (…)“ и т.н. (до 15 реда, после
  „… и още N“). Досега беше само общото „Никоя от избраните … не е в
  Подготовка“ (Любо 08.12: „да казва по-ясно какъв му е проблемът“). Без
  миграция.

### Fixed
- 7 стари превода (фоновата подготовка, „В подготовка“, допълването от
  остатъци, „Разкрой: …“) не излизаха на български: липсваха в `.pot`, а
  Odoo смята реда от `bg_BG.po` без двойник в `.pot` за остарял и го
  прескача. Добавени в `.pot` заедно с новите.

## [19.0.2.35.1] - 2026-12-07

### Fixed
- Диаграмата (Gantt) на производствените поръчки гърмеше с `KeyError:
  'preparation'`, щом в периода има МО в подготовка: речникът на
  `mrp_workorder` (EE) за `state_color` не знае нашето състояние.
  „Подготовка“ вече е оранжева (2), останалите състояния — по стандарта.
  Поправката е в `_compute_field_value`, а не в `_compute_state_color`, за да
  не зависи от реда на зареждане спрямо `mrp_workorder`, който НЕ е в
  depends; без него кодът не се задейства. Временното копие в
  `teolino_mrp_shop_planning` 19.0.1.11.2 може да се махне. Без миграция.

## [19.0.2.34.1] - 2026-11-29

### Fixed
- Манифестът вече зависи от `mrp_cutting_optimization`. Полето
  `staged_cutting_optimization_id` на МО сочи `mrp.cutting.optimization` и без
  зависимостта инсталацията на чиста база падаше с „unknown comodel_name“,
  когато разкроят не е зареден преди модула. Без миграция.

## [19.0.2.34.0] - 2026-11-14

### Added

- Порт от 18.0.2.32.4 → 18.0.2.34.0 (снимката на RC1 от 14.11):
  №258 презареждането на допълването на разкроя — таванът е Max × (1 + p),
  p е настройка на фирмата `cutting_topup_overfill` (0–50 %, по подразбиране
  50), колона „Таван“ в екрана за одобрение; №265 „Одобри“ потвърждава
  заменящия разкрой (`_cut_confirm_takeover` на плъгина, ако го има) и
  отхвърленият разкрой маха само своите разпределения; тестовете вървят и
  на копие на жива база (езикът en_US, известията се филтрират).

### Changed (адаптации за 19)

- Настройката е в блока Planning след MPS — в 19 `security_lead_time` вече
  не е в настройките на mrp.
- Кратното на точката за поръчка остава `_staged_rule_multiple`
  (`replenishment_uom_id`), таванът се смята върху него.

## [19.0.2.32.4] - 2026-10-22

### Added

- Порт от 18.0.2.27.4 → 18.0.2.32.4: ПфП е фонова задача (queue_job, канал
  `root.staged_preparation`) — задача А само разкроява и чака одобрение
  (`awaiting`), задача Б резервира, пренася в Pre-Production и стартира;
  състояния queued / awaiting / releasing / failed; прогресът в
  `mrp.production.prep.progress` (свой курсор); съветникът за одобрение
  (Да / Да, с допълването / Без допълване / Не); допълването на разкроя от
  остатъците (`mrp.production.topup`, отметка `cutting_topup` на категорията,
  ADR-0099); JS услугата `staged_cut_ready` (известие / формата сама);
  филтрите, лентите и бутоните; колоната „Разкрой“ в списъка на МО.

### Changed (адаптации за 19)

- `_sql_constraints` отпадна — ограничението на прогреса е `models.Constraint`.
- `stock.warehouse.orderpoint.qty_multiple` отпадна — кратното на точката за
  поръчка е `replenishment_uom_id`, преведено в единиците на артикула.
- `kerf_mm` на модела на разкроя и `picking_ids` на разкроя идват с
  mrp_cutting_optimization 1.36 — до тогава се четат меко (срез 0, без
  трансфери на разкроя).
- Тестовете: `registry_enter_test_mode()` вместо `Registry.enter_test_mode`.

## [19.0.2.27.4] - 2026-10-18

### Changed

- Порт към Odoo 19 от продовата линия 18.0.2.27.4 (функционално идентично;
  догонва първия порт 19.0.2.20.0 с делтата 18.0.2.20.0 → 18.0.2.27.4:
  №93 остатъкът се ражда при PfP и лотът му се сменя в буфера през
  `stock_lot_relabel`, старият остатък пътува с PC като цял прът, откатът
  отказва PC-тата цели; №116 пробен разкрой при отказ и резюме в прозореца
  за старт; №117 опаковката-прът на реда на PC; №119 Plan от списъка;
  №120 пикът е планът минус физическите цели пръти в буфера; №159 Unplan
  връща preparation → confirmed).
- `procurement.group` отпадна в 19: подготвителните пикове, консумациите,
  старите остатъци в PC и остатъчните движения носят `reference_ids`
  (stock.reference) на МО-то; при липса на препратка тя се създава.
- `stock.valuation.layer` отпадна в 19: `_cal_price` чете `stock.move.value`
  (положителна величина), а количеството на готовото се сумира по всички
  готови движения — реплика на `mrp_account._cal_price` от 19.
- `stock.move` няма `name` в 19: създадените движения носят `origin`.
- `product.packaging` отпадна в 19 (№117): опаковката-прът е мерна единица от
  `product.uom_ids`, а редът я носи в `packaging_uom_id`; категориите на
  мерките отпаднаха — „дължина“ = обща референция с метъра. Колоната „Bars“
  е ядровата `packaging_uom_qty`, преместена до „Demand“.

## [18.0.2.1.0] - 2026-05-28

### Changed (BREAKING)

- Preparation gate-ът се мести **след** Plan (Enterprise/community Plan
  button), вместо след Confirm. Това решава регресията при lot-tracked MTO
  продукти (стъкла, армировка), при които PO drafts не се раждаха докато
  MO стои в preparation.
- `button_plan` override: след native super(), MO с `staged_preparation_enabled`
  flip-ва state от `'confirmed'` към `'preparation'`. State machine става:
  draft → confirmed (PO/Pick раждат се) → planned/preparation → progress.
- `action_confirm` override премахнат — confirm flow работи нативно, цялата
  MTO chain (Pick/Store pickings, PO drafts) се ражда нормално.
- `_get_move_raw_values` / `_get_move_finished_values` override-ите
  премахнати — endpoint manipulation вече не е нужна. Pull rules работят
  нативно срещу pbm_loc / sam_loc.
- `stock.move._adjust_procure_method` override премахнат — MTO chain не се
  suppress-ва вече.
- `action_prepare_production` опростен — само state flip
  `'preparation' → 'confirmed'`, без endpoint swap или procurement re-trigger
  (всичко вече материализирано).
- `_staged_intermediate_active` / `_staged_warehouse` helpers премахнати
  (без consumers вече).

### Migration note

При upgrade върху MO-та в стара preparation state (от 18.0.2.0.0): тяхното
state остава `'preparation'`, но raw moves вече имат WH/Stock endpoints
вместо pbm_loc. Operator нужно е да натисне Prepare → confirmed; ако
warehouse е 2/3-step, raw moves ще останат с лоша location (без Pick
picking). Препоръка: преди upgrade завършете всички preparation MOs или
cancel-нете ги.

## [18.0.2.0.0] - 2026-05-26 (superseded by 18.0.2.1.0)

### Changed (BREAKING)

- Махнат `stage` Selection field. Lifecycle gate-ът сега се изразява чрез
  нова стойност `'preparation'` в нативния `mrp.production.state` Selection
  (между `'confirmed'` и `'progress'`), вмъкната чрез `selection_add`.
- `action_confirm` override: след native confirm flow, MO с
  `staged_preparation_enabled=True` се premества от state `'confirmed'` в
  state `'preparation'`. MO без enabled flag остават в `'confirmed'`.
- `action_prepare_production`: преход `'preparation' → 'confirmed'` (вместо
  `'intermediate' → 'prepared'` както в 18.0.1.x).
- View опростен: премахнат отделен stage statusbar widget. Native state
  statusbar показва `'Preparation'` като нова стъпка автоматично.
- Бутон "Prepare for Production" видим само при `state='preparation'`.
- `_staged_intermediate_active()` сега check-ва `state == 'preparation'`
  вместо `stage == 'intermediate'`.

### Migration note

Деинсталацията използва `ondelete={'preparation': 'set default'}` — при
unins на модула MO-та в state `'preparation'` се recompute-ват от
`_compute_state` спрямо текущото състояние на raw/finished moves (обикновено
обратно към `'confirmed'`).

## [18.0.1.1.0] - 2026-05-26 (superseded by 18.0.2.0.0)

### Fixed

- Pick picking беше раждан въпреки endpoint swap в intermediate stage.
  Причина: `manufacture_mto_pull_id` (глобално MTO правило Stock→Production,
  активно в 2/3-step warehouses) match-ваше swap-натите endpoints (raw
  Stock→Production) в `_adjust_procure_method` и flip-ваше raw moves на
  MTO. Последвалата MTO chain decompose-ваше Stock→Production през
  `pbm_route_id` rules и раждаше Pick picking.
- Override на `stock.move._adjust_procure_method`: за raw moves чий MO е в
  intermediate stage force `procure_method='make_to_stock'` и skip super.
  Това прекъсва MTO chain преди да тръгне.
- `_get_move_raw_values` сега също сетне `procure_method='make_to_stock'`
  в intermediate stage — defensive coverage за код пътища, които не минават
  през `action_confirm` (например manually-added raw lines).

### Changed

- `_action_prepare_production_one`: stage flip-ва на 'prepared' ПРЕДИ
  re-confirm-а на moves. Така `_adjust_procure_method` ще работи нативно
  при re-confirm. Допълнително force `procure_method='make_to_order'` на
  swap-нати raw moves преди `_action_confirm(merge=False)` — за да се
  задейства MTO chain нативно и Pick picking да се роди.

## [18.0.1.0.0] - 2026-05-25

### Added

- Initial release. Two-stage MO lifecycle:
  - `mrp.production.stage` Selection (intermediate/prepared), default
    intermediate, copy=False, tracking.
  - `mrp.production.staged_preparation_enabled` related field from
    picking_type for view conditional display.
  - `stock.picking.type.staged_preparation_enabled` boolean flag — per
    manufacturing operation type. Disabled by default → existing flows
    untouched.
- Override `mrp.production._get_move_raw_values` — when stage='intermediate'
  AND enabled: force `location_id = warehouse.lot_stock_id` (bypass
  pbm_loc buffer).
- Override `mrp.production._get_move_finished_values` — same logic for
  `location_dest_id` (bypass sam_loc buffer).
- New action `mrp.production.action_prepare_production` (button "Prepare for
  Production"):
  - Swap raw moves' `location_id` back to `warehouse.pbm_loc_id` (2/3-step)
  - Swap finished moves' `location_dest_id` back to `warehouse.sam_loc_id` (3-step)
  - Auto-create `procurement_group_id` if missing (prevent picking merge across MOs)
  - Re-confirm affected moves via `_action_confirm(merge=False)` to trigger
    pull rules natively → Pick/Store pickings born
  - Idempotent: 1-step warehouse → logical no-op, stage flips прежно
- View extensions:
  - `stock.picking.type` form: Staged Preparation group on General page
    (only visible for `code='mrp_operation'`).
  - `mrp.production` form: stage statusbar widget + "Prepare for Production"
    header button (conditional на enabled + stage='intermediate' + state ∈
    {confirmed, progress}).

### Known limitations

- Reverse transition `prepared → intermediate` not supported (high-risk
  cancel + restore pattern; reserved for future iteration after consultant
  review).
- Multi-level BoM: module acts only on the current MO, not cascading to
  sub-procurements.
