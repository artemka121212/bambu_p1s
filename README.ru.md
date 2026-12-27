[🇬🇧 English](README.md) | 🇷🇺 **Русский**

# Bambu Lab P1S / X2D — Мультиагентная студия CAD, Blender и нарезки

Мультиагентный пайплайн, объединяющий **AI-агентов**, **параметрический CAD (`build123d`)**, **headless Blender 5.2**, **локальный ComfyUI 3D**, **DFM-аудит полостей** и **CLI-проверяемую нарезку в Bambu Studio `2.9.2`** для **Bambu Lab P1S + AMS** (по умолчанию) и **Bambu Lab X2D** (`--printer p1s|x2d`, работает параллельно с Bambu Handy и OrcaSlicer `2.5+`).

> **Откалиброванные профили и заметки:**
> - **Обновлённый профиль Rapid PETG под BS 2.9.2 (что, как и почему):** [`profiles/petg_rapid_black_bs29_v2.json`](profiles/petg_rapid_black_bs29_v2.json) · [`profiles/README.md`](profiles/README.md)
> - **Полный гид по пластикам DeepLee и ELEGOO (PETG, PETG Pro, PLA+, Matte, ASA/ABS, TPU 95A):** [`profiles/DEEPLEE_ELEGOO_GUIDE.md`](profiles/DEEPLEE_ELEGOO_GUIDE.md)
> - **Справочник DeepLee / ELEGOO Rapid PETG (`0.2 / 0.4 / 0.6 / 0.8 мм`):** [`deeplee_rapid_black_petg/README.ru.md`](deeplee_rapid_black_petg/README.ru.md)

---

## Архитектура пайплайна

```
Задача / Чертёж / Фото
   │
   ├─► Параметрический CAD (build123d) или AI 3D (ComfyUI Trellis 2 / Hunyuan3D 2.1)
   │
   ├─► 2D Visual Gate и DFM-аудит (Z-срезы полостей, manifold и кратность стенок)
   │
   ├─► Синхронизация с Blender 5.2 (MANIFOLD surgical-heal, подрезка дна, 6-видовой QA-рендер)
   │
   ├─► Нарезка CLI Bambu Studio 2.9.2 + аудит и пост-обработка G-code
   │
   └─► Готовый .3mf + телеметрия P1S и учёт катушек (совместимо с Bambu Handy)
```

## Ключевые возможности

1. **Мультиагентная оркестрация ([`.agents/`](.agents/), [`AGENTS.md`](AGENTS.md))**
   - Специализированные агенты (`cad_engineer`, `blender_sculptor`, `ai_3d_generator`, `visual_inspector`, `print_slicer`, `printer_telemetry`) соблюдают правила печатаемости, кратность стенок сопла и обязательные проверки перед нарезкой.

2. **Синхронизация с Blender 5.2 / `manifold3d` и визуальный QA ([`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py), [`scripts/render_2d_blueprint.py`](scripts/render_2d_blueprint.py))**
   - Неразрушающий `surgical-heal` через быстрый `manifold3d` с точным резервным `MANIFOLD` булевым солвером Blender 5.2 (лечит сетку без вокселизации и потери острых CAD-граней/резьб), выравнивание базы на `Z = 0`, выемка полости и децимация.
   - Автоматические 2D-чертежи сечений (Visual Gate) и 6-видовые студийные QA-листы с осевым разрезом полости и тепловой картой нависаний.

3. **Параметрический CAD, сборки и локальный AI 3D ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py), [`scripts/comfy_3d_client.py`](scripts/comfy_3d_client.py), [`scripts/reverse_engineer.py`](scripts/reverse_engineer.py))**
   - Аналитическое моделирование в `build123d` (вычитание полостей последним шагом), самонесущие отверстия, посадки под крепёж, проверка коллизий и зазоров сборок (`verify_assembly`), распил крупногабаритных деталей (`> 256 мм`), раскладка с обходом зоны резака `18 × 28 мм` и реверс-инжиниринг по фото с ArUco.
   - Интеграция с локальным ComfyUI (`Trellis 2`, `Hunyuan3D 2.1`, полировка GeometryPack, доработка CAD-болванок и барельефы), проходящая через тот же DFM и Blender QA-контроль.

4. **DFM-аудит и CLI-нарезка Bambu Studio `2.9.2` ([`scripts/dfm_validator.py`](scripts/dfm_validator.py), [`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_inspector.py`](scripts/gcode_inspector.py), [`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**
   - Послойное Z-сканирование через `shapely` ловит запломбированные каналы, замкнутые пустоты, неслитые оболочки и тонкие стенки (`0.4 / 0.6 мм`), автоматически защищая полые детали флагом `support_on_build_plate_only = 1`.
   - Запись проверенной C++ JSON-схемы **Bambu Studio `02.09.02.65`** (`str` / `list[str]`): откалиброванные профили под `0.2 / 0.4 / 0.6 / 0.8 мм`, охлаждение `consistent_surface` (равномерный глянец), глажка интерфейса поддержек (`--support-ironing`), нативные мосты зенковок (`--counterbore-bridging`), процедурный fuzzy skin (`perlin`, `voronoi` и др.), `--alternate-extra-wall`, `--scarf-seam`, `--ironing`, `--dual` PLA/PETG интерфейс, явный `M900` PA и `Aux Fan = 0%` для PETG.
   - Каждый `.3mf` проверяется через `bambu-studio.exe --slice 0` (или опционально `--slicer orca --z-contouring` для OrcaSlicer `2.5+`) и `gcode_inspector.py`; `gcode_postprocess.py` добавляет `brick-layers` (+ `--sine-infill`), `zaa` (Z Anti-Aliasing), `non-planar-ironing`, `layer-rescue`, `inject-pause` и `fuzzy-band` с пересчётом `.md5` в верхнем регистре.

5. **Телеметрия P1S, оффлайн-проверка камеры и учёт катушек ([`scripts/bambu_p1s_client.py`](scripts/bambu_p1s_client.py), [`scripts/spool_ledger.py`](scripts/spool_ledger.py))**
   - Локальная телеметрия MQTT/TLS (мульти-AMS и внешняя катушка `vt_tray`, влажность `Grade A–E`), снимки с камеры (`work/cam_checks/`), инспекция `.3mf`, локальный оффлайн-анализ кадров на брак (`check-frame` / `watch --spaghetti-watch`), защита от перегрева PLA при сушке AMS и блокируемый учёт не-RFID катушек с историей печати, экспортом `OpenTag3D` и опциональной синхронизацией `SPOOLMAN_URL`.

---

## Быстрый старт

1. Скопируйте `.env.example` в `.env` и укажите локальные параметры P1S (`BAMBU_*`) и опционально X2D (`BAMBU_X2D_*`, `DEFAULT_PRINTER=p1s`), а также пути к инструментам (`BLENDER_EXE`, `BAMBU_STUDIO_EXE`, опционально `ORCA_SLICER_EXE` / `COMFYUI_*`).
2. Запускайте команды из корня репозитория:

```powershell
# Проверить слоты, PA-статус и индекс влажности AMS
python scripts/bambu_p1s_client.py status

# Проверить геометрию и внутренние полости
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# Лечение сетки через MANIFOLD и 6-видовой QA-лист
python scripts/blender_mesh_tools.py surgical-heal models/demo_p1s_mounting_bracket.stl projects/demo/models/healed.stl
python scripts/render_visual_qa.py models/demo_p1s_mounting_bracket.stl output/renders/demo_QA_SHEET.png

# Собрать и проверить .3mf с профилем Rapid PETG под Bambu Studio 2.9.2 (P1S или X2D)
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --ams-slot 1 --scarf-seam contour
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --printer x2d --material petg_rapid_bs29 --dual
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --printer x2d --material elegoo_asa_abs --chamber-temp 65

# Пост-обработка G-code (BrickLayers + синусоидальное заполнение, ZAA, непланарная глажка)
python scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf --sine-infill
python scripts/gcode_postprocess.py zaa output/part.gcode.3mf
python scripts/gcode_postprocess.py non-planar-ironing output/part.gcode.3mf

# Запустить автотесты (включая реальную проверку нарезки CLI Bambu Studio)
pytest -v
```

---

## Структура репозитория

| Папка | Содержимое |
| :--- | :--- |
| `.agents/` | Профили агентов, правила печати/оборудования и навыки |
| `scripts/` | Модули Blender и QA-рендера, CAD/сборки, DFM-валидатор, сборщик под Bambu Studio `2.9.2`, пост-обработка/инспектор G-code, клиент ComfyUI 3D, телеметрия P1S и учёт катушек |
| `profiles/` | Откалиброванные JSON-профили (`petg_rapid_black_bs29_v2.json`, `elegoo_petg_pro.json`, `elegoo_asa_abs.json`, `elegoo_tpu_95a.json`, PLA/PETG), `DEEPLEE_ELEGOO_GUIDE.md`, базовые схемы BS `02.09.02.65` (P1S и X2D) и `spools.example.json` |
| `deeplee_rapid_black_petg/` | Двуязычный справочник по профилю DeepLee / ELEGOO Rapid PETG Black (`0.2 / 0.4 / 0.6 / 0.8 мм`) |
| `models/` | Эталонный параметрический пример (`demo_p1s_mounting_bracket`) |
| `tests/` | Набор автотестов `pytest` (`test_studio_pipeline.py`, `test_cad_dfm_blender.py`, `test_slicer_gcode_safety.py`, `test_printer_spool_cli.py`, `test_x2d_and_filaments.py`) |
