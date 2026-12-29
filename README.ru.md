[🇬🇧 English](README.md) | 🇷🇺 **Русский**

# Bambu Lab P1S и X2D — AI-агент для CAD, Blender и нарезки 3D-моделей

Самостоятельный, полностью оффлайн **инструментарий AI-агента для 3D-печати на Bambu Lab P1S и X2D**, объединяющий **параметрический CAD (`build123d`)**, **DFM-аудит полостей**, **быстрое лечение сеток `manifold3d` + headless Blender 5.2 с 6-видовым QA** и **CLI-проверяемую нарезку в Bambu Studio `2.9.2`** (с опциональной поддержкой OrcaSlicer `2.5+`).

Никаких ключей принтера, серверов телеметрии и облачных зависимостей — только инженерный CAD/DFM, визуальные QA-листы, откалиброванные профили пластиков и проверенные `.3mf`-проекты, готовые к печати.

> **Откалиброванные профили Bambu Lab P1S и справочники:**
> - **Профиль Rapid PETG Black под BS 2.9.2 (`Q12`, `0.2 / 0.4 / 0.6 / 0.8 мм`):** [`profiles/petg_rapid_black_bs29_v2.json`](profiles/petg_rapid_black_bs29_v2.json) · [`profiles/README.md`](profiles/README.md)
> - **Гид по пластикам DeepLee и ELEGOO (Rapid PETG Black/White, PETG Pro, Rapid PLA+, PLA Matte, ASA/ABS, TPU 95A):** [`profiles/DEEPLEE_ELEGOO_GUIDE.md`](profiles/DEEPLEE_ELEGOO_GUIDE.md)
> - **Матрица DeepLee / ELEGOO Rapid PETG под 4 сопла:** [`deeplee_rapid_black_petg/README.ru.md`](deeplee_rapid_black_petg/README.ru.md)

---

## Архитектура пайплайна

```
Задача / Чертёж / Фото
   │
   ├─► Параметрический CAD и сборки (build123d, Gridfinity, openGrid, резьбы, реверс-инжиниринг ArUco)
   │
   ├─► 2D Visual Gate и DFM-аудит (Z-срезы полостей, manifold, нависания и кратность стенок сопла)
   │
   ├─► Лечение сетки и визуальный QA (manifold3d / Blender 5.2 MANIFOLD surgical-heal + 6-видовой лист)
   │
   ├─► CLI-нарезка Bambu Studio 2.9.2 + аудит и безопасная пост-обработка G-code
   │
   └─► Готовый к печати P1S .3mf + 6-видовой QA-лист
```

## Ключевые возможности

1. **Мультиагентные инженерные правила ([`.agents/`](.agents/), [`AGENTS.md`](AGENTS.md))**
   - Четыре специализированных агента (`cad_engineer`, `blender_sculptor`, `visual_inspector`, `print_slicer`) и восемь навыков обеспечивают герметичную manifold-топологию, правильный порядок вычитания полостей, кратность стенок (`0.42 / 0.62 мм`) и обязательные проверки перед нарезкой.

2. **Параметрический CAD, сборки и реверс-инжиниринг ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py), [`scripts/calibration_suite.py`](scripts/calibration_suite.py), [`scripts/reverse_engineer.py`](scripts/reverse_engineer.py))**
   - Аналитическое моделирование в `build123d`: самонесущие каплевидные отверстия, посадки под латунные втулки, контейнеры Gridfinity, панели/замки openGrid, распил крупных деталей (`> 256 мм`) на бабочки, аудит коллизий и центра тяжести (`verify_assembly`), раскладка с обходом зоны резака `18 × 28 мм`, барельефы и реверс-инжиниринг по фото с ArUco.

3. **Быстрый `manifold3d` + Blender 5.2 и 6-видовой QA ([`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py), [`scripts/render_2d_blueprint.py`](scripts/render_2d_blueprint.py))**
   - Неразрушающий `surgical-heal` через быстрый `manifold3d` с резервным `MANIFOLD` / `EXACT` солвером Blender 5.2 (чинит сетку без вокселизации острых граней и резьб), подрезка дна на `Z = 0`, выемка полости и децимация.
   - Автоматические 2D-чертежи сечений (Visual Gate) и 6-видовые QA-листы с осевым разрезом полостей, разметкой зоны резака P1S `18 × 28 мм` и тепловой картой нависаний.

4. **DFM-аудит и CLI-нарезка Bambu Studio `2.9.2` ([`scripts/dfm_validator.py`](scripts/dfm_validator.py), [`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_inspector.py`](scripts/gcode_inspector.py), [`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**
   - Послойное Z-сканирование через `shapely` ловит запломбированные каналы, замкнутые пустоты, неслитые оболочки, нависания и тонкие стенки (`0.2 / 0.4 / 0.6 / 0.8 мм`), автоматически включая `support_on_build_plate_only = 1` для полых деталей.
   - Запись проверенной C++ JSON-схемы **Bambu Studio `02.09.02.65`** (`str` / `list[str]`) для **P1S** (`--printer p1s`, по умолчанию) и **X2D** (`--printer x2d`, двухсопловой `--dual` с нулевой продувкой и активной камерой `65 °C`): откалиброванные профили (`Aux Fan = 0%` для PETG/ASA/TPU, точный PWM вытяжки, явный `M900` PA), охлаждение `consistent_surface`, глажка поддержек, нативные мосты зенковок, процедурный fuzzy skin (`perlin`, `voronoi`), `--alternate-extra-wall`, `--scarf-seam`, `--ironing` и `--dual` PLA/PETG интерфейс поддержек.
   - Каждый `.3mf` проверяется через `bambu-studio.exe --slice 0` (или опционально `--slicer orca --z-contouring` для OrcaSlicer `2.5+`) и `gcode_inspector.py`; `gcode_postprocess.py` добавляет дугобезопасные `brick-layers` (+ `--sine-infill`), `zaa`, `non-planar-ironing`, `layer-rescue`, `inject-pause` и `fuzzy-band` с атомарным пересчётом `.md5` в верхнем регистре.

---

## Быстрый старт

### Вариант A — Установка в 1 запрос через AI-агента (Claude Code, Codex, Cursor, Antigravity)

Склонируйте репозиторий, откройте его в **Claude Code**, **OpenAI Codex**, **Cursor** или **Antigravity** и напишите агенту:

> *«Установи и настрой этого 3D-агента под Bambu P1S на моём компьютере.»*

Агент сам прочитает [`AGENTS.md`](AGENTS.md) / [`CLAUDE.md`](CLAUDE.md), запустит диагностику [`scripts/setup_doctor.py`](scripts/setup_doctor.py) (работает на стандартном Python без библиотек), проверит **Python 3.11+ / `.venv`**, **Git**, **Bambu Studio `2.9.2+`**, **Blender `5.2+`**, опциональный **OrcaSlicer `2.5+`** и рекомендуемые MCP-плагины (**Context7**, **Blender MCP**), и сразу предложит доустановить всё недостающее и прогнать тесты `pytest`.

### Вариант B — Ручная установка

```bash
# 1. Проверить окружение (Python 3.11+, Git, Bambu Studio, Blender, опционально OrcaSlicer и плагины)
python scripts/setup_doctor.py

# 2. Автоматически создать .venv, установить requirements.txt и прописать пути программ в .env
python scripts/setup_doctor.py --install-python-env

# (Опционально: установить недостающие программы через winget/brew после проверки списка)
python scripts/setup_doctor.py --install-missing-apps --confirm-install
```

### Запуск пайплайна P1S

```bash
# 1. DFM-аудит эталонного параметрического кронштейна
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# 2. Неразрушающее лечение сетки и 6-видовой студийный QA-лист
python scripts/blender_mesh_tools.py surgical-heal models/demo_p1s_mounting_bracket.stl projects/demo/models/healed.stl
python scripts/render_visual_qa.py models/demo_p1s_mounting_bracket.stl output/renders

# 3. Сборка и CLI-проверка P1S .3mf с откалиброванным профилем Rapid PETG (0.4 мм или 0.6 мм)
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.4 --mode precision
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --scarf-seam contour

# 4. Опционально: OrcaSlicer 2.5+ или пост-обработка G-code
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --slicer orca --z-contouring
python scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf --sine-infill

# 5. Запуск полного набора автотестов (включая реальную CLI-нарезку Bambu Studio)
pytest -v
```

---

## Структура репозитория

| Папка | Содержимое |
| :--- | :--- |
| `.agents/` | Агенты (`cad_engineer`, `blender_sculptor`, `visual_inspector`, `print_slicer`), правила печати/оборудования P1S и навыки |
| `scripts/` | Диагностика и установщик (`setup_doctor`), параметрический CAD и сборки (`cad_core`, `assembly_core`, `calibration_suite`, `relief_generator`, `reverse_engineer`, `cylinder_projector`), DFM-валидатор, лечение `manifold3d`/Blender 5.2 и QA-рендер, сборщик под Bambu Studio `2.9.2`, инспектор и пост-обработка G-code |
| `profiles/` | Откалиброванные JSON-профили P1S / X2D (`petg_rapid_black_bs29_v2.json`, `deeplee_petg_rapid.json`, `deeplee_petg_rapid_white.json`, `black_petg_hf_calibrated.json`, `deeplee_pla_plus_rapid.json`, `elegoo_pla_matte.json`, `elegoo_petg_pro.json`, `elegoo_asa_abs.json`, `elegoo_tpu_95a.json`), `DEEPLEE_ELEGOO_GUIDE.md` и базовые схемы BS `02.09.02.65` для P1S и X2D |
| `deeplee_rapid_black_petg/` | Двуязычный справочник по профилю DeepLee / ELEGOO Rapid PETG Black (`0.2 / 0.4 / 0.6 / 0.8 мм`) |
| `models/` | Эталонный параметрический пример (`demo_p1s_mounting_bracket.{step,stl,3mf}`) |
| `tests/` | Набор автотестов `pytest` (`test_cad_dfm_blender.py`, `test_slicer_gcode_safety.py`, `test_studio_pipeline.py`, `test_x2d_and_filaments.py`, `test_audit_regressions.py`) |
