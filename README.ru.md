[🇬🇧 English](README.md) | 🇷🇺 **Русский**

# 🖨️ Bambu Lab P1S Autonomous 3D Engineering & Slicing Studio

Автономная инженерная система 3D-моделирования (`build123d` + `bd_warehouse`), многодетальных сборок (`assembly_core.py`), реверс-инжиниринга по фото с ArUco (`reverse_engineer.py`), глубокого DFM-контроля внутренних полостей (`dfm_validator.py`), хирургического лечения сетки (Blender 5.2), AI-генерации органики и цветной AMS-живописи (`ComfyUI Trellis 2` / `Hunyuan3D 2.1` / `relief_generator.py`), 6-видового рентген-QA и CLI-проверенной сборки `.3mf` для **Bambu Lab P1S + AMS**.

> **Отдельные справочники и профили:**
> - **Профиль чёрного PETG:** [DeepLee PETG Rapid Black (`0.2 / 0.4 / 0.6 / 0.8 мм`)](deeplee_rapid_black_petg/README.ru.md)
> - **Все пресеты филаментов:** [`profiles/README.md`](profiles/README.md)
> - **Удалённая сушка в AMS 2 Pro:** [`ams_drying/README.md`](ams_drying/README.md)

---

## 🚀 Ключевые возможности

1. **Параметрический CAD и FDM-механика ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py))**:
   - Аналитическое моделирование в `build123d` по правилу `Keep-Out Cavity Subtracted Last`, самонесущие горизонтальные отверстия `Teardrop`, посадки под вплавляемые латунные гайки, карманы под закладные магниты/гайки (с точным Z под `--pause-at-z`), расчётные защёлки и print-in-place шарниры с 45° коническими пинами.
   - Проверка сборок `verify_assembly` (B-rep коллизии + зазоры `cKDTree` + центр тяжести), авто-распил деталей `> 256 мм` на замки «ласточкин хвост», генераторы `Gridfinity` и `openGrid`, а также 2D авто-раскладка на стол `256 × 256 мм` с обходом зоны резака `18 × 28 мм`.
2. **Глубокий контроль полостей и геометрии ([`scripts/dfm_validator.py`](scripts/dfm_validator.py))**:
   - Послойное Z-сканирование сечений через `shapely` мгновенно выявляет «запломбированные» внутренние каналы, замурованные пузыри, неслитые булевы оболочки и стенки тоньше кратности сопла (`0.42 мм` / `0.62 мм`).
   - Разделяет внешние навесы и внутренние потолки над полостями, автоматически защищая полые детали флагом `support_on_build_plate_only = 1`.
3. **Хирургическое лечение сетки и 6-видовой QA ([`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py))**:
   - `surgical-heal` лечит сетку через точный `MANIFOLD` булев солвер Blender 5.2 без вокселизации — 100% сохранность резьб, посадок и плоских CAD-граней.
   - Генерирует 2D-чертежи сечений (`render_2d_blueprint.py`) и 6-видовой студийный QA-лист с осевым разрезом полости и тепловой картой нависаний.
4. **Проверка нарезки через CLI Bambu Studio и пост-обработка G-code ([`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**:
   - Поддержка сопел `0.2 / 0.4 / 0.6 / 0.8 мм`, откалиброванные профили PETG/PLA (`Aux Fan = 0%`, явный `M900 K...`), `--dual` PLA/PETG интерфейс поддержек, паузы `--pause-at-z` (`M400 U1`), послойные смены цветов `--color-swap` через `--assemble`, `--scarf-seam`, `--ironing`, `--fuzzy-skin` и `--ams-eco` (`long_retractions_when_cut`, `flush_into_infill`, расчёт сброса по яркости).
   - Обязательная проверка `--slice 0` и аудит G-code ([`scripts/gcode_inspector.py`](scripts/gcode_inspector.py)).
   - Пост-обработка `.gcode` / `.gcode.3mf` (с пересчётом `.md5`): `brick-layers` (+Z прочность), `layer-rescue` (восстановление сорванной печати строго через `G28 X Y`), `inject-pause` и зональный `fuzzy-band`.
5. **Телеметрия P1S, локальный `Skip Objects` и калибровка ([`scripts/bambu_p1s_client.py`](scripts/bambu_p1s_client.py), [`scripts/calibration_suite.py`](scripts/calibration_suite.py))**:
   - Локальные MQTT (8883) и Implicit FTPS (990): катушки AMS, влажность (`5 = Grade A .. 1 = Grade E`), камера RTSP, `inspect-3mf`, префлайт-проверка материала/влажности/веса, подтверждаемый `start-print`, локальный `skip` (`skip_objects`) и сушка в AMS 2 Pro (`dry` / `dry-stop`).
   - 15-минутная калибровочная карта (`calibration_suite.py`) и многоцветная AMS-живопись по TD-пропусканию (`relief_generator.py --ams-painting`).

---

## 🛠️ Быстрый старт и основные команды

1. Скопируйте `.env.example` в `.env` и заполните локальные данные принтера (`BAMBU_IP`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE`) и пути к инструментам (`BLENDER_EXE`, `BAMBU_STUDIO_EXE`, `COMFYUI_URL`).
2. Запускайте команды из корня репозитория:

```powershell
# 1. Проверить катушки и индекс влажности в AMS (Index >= 3 / Grade A-C — сухо)
python scripts/bambu_p1s_client.py status

# 2. Создать изолированную папку нового проекта (без захламления output/)
python scripts/project_manager.py init --name my_enclosure --type cad

# 3. Проверить геометрию, полости и толщину стенок
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# 4. Сгенерировать 2D-чертёж сечений полости (2D Visual Gate)
python scripts/render_2d_blueprint.py models/demo_p1s_mounting_bracket.step

# 5. Собрать проверенный слайсером .3mf с профилем DeepLee PETG Rapid Black и Scarf Seam
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material deeplee_petg_rapid --nozzle 0.4 --mode mechanical --ams-slot 1 --scarf-seam contour

# 6. Пост-обработка G-code (BrickLayers / Layer Rescue), калибровка и AMS-живопись
python scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf
python scripts/gcode_postprocess.py layer-rescue output/part.gcode.3mf --resume-z 12.4
python scripts/calibration_suite.py generate --out-dir projects/cal/models
python scripts/relief_generator.py art.png --ams-painting --width 120 --build-3mf output/art_painting.3mf
```

---

## 📁 Структура репозитория

| Папка | Назначение |
| :--- | :--- |
| `scripts/` | Модули CAD, DFM-аудита, Blender-лечения, нарезки `.3mf`, пост-обработки G-code, калибровки и клиента P1S |
| `profiles/` | Откалиброванные JSON-профили (`DeepLee PETG Rapid Black`, `Black PETG-HF`, `PLA/PLA+`) и базовая схема P1S |
| `deeplee_rapid_black_petg/` | Отдельное двуязычное описание профиля **DeepLee PETG Rapid Black** (`0.2 / 0.4 / 0.6 / 0.8 мм`) |
| `ams_drying/` | Справочник по удалённому запуску и контролю сушки в AMS 2 Pro |
| `models/` | Эталонный параметрический пример (`demo_p1s_mounting_bracket`) |
| `.agents/` | Профили специализированных агентов, правила печати и шаблоны ComfyUI |
