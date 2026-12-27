[🇬🇧 English](README.md) | 🇷🇺 **Русский**

# Bambu Lab P1S — Мультиагентная студия CAD, Blender и нарезки

Автономный мультиагентный пайплайн, объединяющий **AI-агентов**, **параметрический CAD (`build123d`)**, **быстрый `manifold3d` + headless Blender 5.2**, **локальный ComfyUI 3D**, **DFM-аудит полостей** и **CLI-проверяемую нарезку в Bambu Studio `2.9.2`**, откалиброванный под **Bambu Lab P1S + Textured PEI** (по умолчанию, с опциональной поддержкой `--printer x2d` и `--slicer orca`).

> **Откалиброванные профили P1S и справочники:**
> - **Профиль Rapid PETG Black под BS 2.9.2 (`Q12`, `0.2 / 0.4 / 0.6 / 0.8 мм`):** [`profiles/petg_rapid_black_bs29_v2.json`](profiles/petg_rapid_black_bs29_v2.json) · [`profiles/README.md`](profiles/README.md)
> - **Полный гид по пластикам DeepLee и ELEGOO (Rapid PETG Black/White, PETG Pro, Rapid PLA+, PLA Matte, ASA/ABS, TPU 95A):** [`profiles/DEEPLEE_ELEGOO_GUIDE.md`](profiles/DEEPLEE_ELEGOO_GUIDE.md)
> - **Матрица DeepLee / ELEGOO Rapid PETG под 4 сопла:** [`deeplee_rapid_black_petg/README.ru.md`](deeplee_rapid_black_petg/README.ru.md)

---

## Архитектура пайплайна

```
Задача / Чертёж / Фото
   │
   ├─► Параметрический CAD (build123d) или AI 3D (ComfyUI Trellis 2 / Hunyuan3D 2.1)
   │
   ├─► 2D Visual Gate и DFM-аудит (Z-срезы полостей, manifold, нависания и кратность стенок)
   │
   ├─► Лечение сетки и визуальный QA (manifold3d / Blender 5.2 MANIFOLD surgical-heal + 6-видовой лист)
   │
   ├─► CLI-нарезка Bambu Studio 2.9.2 + аудит и безопасная пост-обработка G-code
   │
   └─► Готовый .3mf + 6-видовой QA-лист (работает на 100% оффлайн, без подключения к телеметрии)
```

## Ключевые возможности

1. **Мультиагентные правила ([`.agents/`](.agents/), [`AGENTS.md`](AGENTS.md))**
   - Специализированные агенты (`cad_engineer`, `blender_sculptor`, `ai_3d_generator`, `visual_inspector`, `print_slicer`, `printer_telemetry`) соблюдают правила печатаемости, кратность стенок сопла (`0.42 / 0.62 мм`), порядок вычитания полостей и обязательные проверки перед нарезкой.

2. **Быстрый `manifold3d` + Blender 5.2 и визуальный QA ([`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py), [`scripts/render_2d_blueprint.py`](scripts/render_2d_blueprint.py))**
   - Неразрушающий `surgical-heal` через быстрый `manifold3d` с резервным `MANIFOLD` / `EXACT` солвером Blender 5.2 (лечит сетку без вокселизации острых CAD-граней и резьб), выравнивание базы на `Z = 0`, выемка полости и децимация.
   - Автоматические 2D-чертежи сечений (Visual Gate) и 6-видовые студийные QA-листы с осевым разрезом полости, разметкой зоны резака P1S `18 × 28 мм` и тепловой картой нависаний.

3. **Параметрический CAD, сборки и локальный AI 3D ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py), [`scripts/comfy_3d_client.py`](scripts/comfy_3d_client.py), [`scripts/reverse_engineer.py`](scripts/reverse_engineer.py))**
   - Аналитическое моделирование в `build123d` (вычитание полостей последним шагом), самонесущие каплевидные отверстия, посадки под латунные втулки, контейнеры Gridfinity, панели/замки openGrid, распил крупных деталей (`> 256 мм`) на бабочки, аудит коллизий и центра тяжести (`verify_assembly`), раскладка с обходом зоны резака и реверс-инжиниринг по фото с ArUco.
   - Интеграция с локальным ComfyUI (`Trellis 2`, `Hunyuan3D 2.1`, полировка GeometryPack и барельефы), проходящая через тот же DFM и QA-контроль.

4. **DFM-аудит и CLI-нарезка Bambu Studio `2.9.2` ([`scripts/dfm_validator.py`](scripts/dfm_validator.py), [`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_inspector.py`](scripts/gcode_inspector.py), [`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**
   - Послойное Z-сканирование через `shapely` ловит запломбированные каналы, замкнутые пустоты, неслитые оболочки, нависания и тонкие стенки (`0.2 / 0.4 / 0.6 / 0.8 мм`), автоматически включая `support_on_build_plate_only = 1` для полых деталей.
   - Запись проверенной C++ JSON-схемы **Bambu Studio `02.09.02.65`** (`str` / `list[str]`): откалиброванные профили P1S (`Aux Fan = 0%` для PETG/ASA/TPU, точный PWM вытяжки, явный `M900` PA), охлаждение `consistent_surface`, глажка интерфейса поддержек (`--support-ironing`), нативные мосты зенковок (`--counterbore-bridging`), процедурный fuzzy skin (`perlin`, `voronoi`), `--alternate-extra-wall`, `--scarf-seam`, `--ironing` и `--dual` PLA/PETG интерфейс.
   - Каждый `.3mf` проверяется через `bambu-studio.exe --slice 0` (или опционально `--slicer orca --z-contouring` для OrcaSlicer `2.5+`) и `gcode_inspector.py`; `gcode_postprocess.py` добавляет дугобезопасные `brick-layers` (+ `--sine-infill`), `zaa`, `non-planar-ironing`, `layer-rescue`, `inject-pause` и `fuzzy-band` с атомарным пересчётом `.md5` в верхнем регистре.

5. **Опциональные локальные утилиты принтера и учёта катушек ([`scripts/bambu_p1s_client.py`](scripts/bambu_p1s_client.py), [`scripts/spool_ledger.py`](scripts/spool_ledger.py))**
   - Полностью опциональные инструменты (никакие учётные данные, IP-адреса, катушки и телеметрия никогда не хранятся в репозитории — при желании настраиваются локально в git-игнорируемых `.env` и `profiles/spools.json`). Поддерживают инспекцию `.3mf`, подтверждаемые LAN-команды, защиту PLA от перегрева при сушке и учёт не-RFID катушек.

---

## Быстрый старт (Оффлайн — текущие настройки P1S, без подключения к телеметрии)

1. Создайте изолированное окружение Python 3.11+ и установите зависимости:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

2. При необходимости скопируйте `.env.example` в `.env`, если Blender / Bambu Studio / OrcaSlicer установлены в нестандартные пути (LAN-ключи принтера необязательны и не нужны для CAD/DFM/нарезки).
3. Запускайте пайплайн P1S из корня репозитория:

```powershell
# Проверить геометрию и полости эталонного кронштейна
.venv\Scripts\python.exe scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# Лечение сетки через manifold3d / Blender MANIFOLD и 6-видовой QA-лист
.venv\Scripts\python.exe scripts/blender_mesh_tools.py surgical-heal models/demo_p1s_mounting_bracket.stl projects/demo/models/healed.stl
.venv\Scripts\python.exe scripts/render_visual_qa.py models/demo_p1s_mounting_bracket.stl output/renders

# Собрать и проверить .3mf для P1S с откалиброванными профилями DeepLee/ELEGOO Rapid PETG (0.4 мм или 0.6 мм)
.venv\Scripts\python.exe scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.4 --mode precision
.venv\Scripts\python.exe scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --scarf-seam contour

# Опционально: OrcaSlicer 2.5+ или пост-обработка G-code
.venv\Scripts\python.exe scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --slicer orca --z-contouring
.venv\Scripts\python.exe scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf --sine-infill

# Запустить полный набор автотестов (36 тестов, включая реальную CLI-нарезку Bambu Studio)
.venv\Scripts\python.exe -m pytest -v
```

---

## Структура репозитория

| Папка | Содержимое |
| :--- | :--- |
| `.agents/` | Профили агентов, правила печати/оборудования и навыки |
| `scripts/` | Параметрический CAD и сборки (`cad_core`, `assembly_core`), DFM-валидатор, инструменты `manifold3d`/Blender 5.2 и QA-рендер, сборщик под Bambu Studio `2.9.2` (`printer_profiles`, `bambu_project_builder`), инспектор/пост-обработка G-code, клиент ComfyUI 3D и опциональные утилиты LAN/катушек |
| `profiles/` | Откалиброванные JSON-профили P1S (`petg_rapid_black_bs29_v2.json`, `deeplee_petg_rapid.json`, `deeplee_petg_rapid_white.json`, `black_petg_hf_calibrated.json`, `deeplee_pla_plus_rapid.json`, `elegoo_pla_matte.json`, `elegoo_petg_pro.json`, `elegoo_asa_abs.json`, `elegoo_tpu_95a.json`), `DEEPLEE_ELEGOO_GUIDE.md`, базовые схемы BS `02.09.02.65` (`p1s` и опционально `x2d`) и шаблон `spools.example.json` |
| `deeplee_rapid_black_petg/` | Двуязычный справочник по профилю DeepLee / ELEGOO Rapid PETG Black (`0.2 / 0.4 / 0.6 / 0.8 мм`) |
| `models/` | Эталонный параметрический пример (`demo_p1s_mounting_bracket.{step,stl,3mf}`) |
| `tests/` | Набор автотестов `pytest` (`36` тестов в 5 модулях) |
