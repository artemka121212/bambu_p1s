# Multi-Agent 3D Printing System (Bambu Lab P1S + AMS)

Autonomous 3D engineering, DFM cavity validation, AI generation, sculpting, 6-view visual QA, and CLI-verified slicing pipeline for Bambu Lab P1S.

---

## 🎯 Фундаментальные принципы работы системы

1. **Visual Gate First (Сначала 2D-чертеж/эскиз — потом 3D)**:
   - Если задача содержит визуальный элемент, орнамент, надпись, логотип или сложную полую форму:
     **СТРОГО СНАЧАЛА**: генерируем 2D-превью или 2D-разрез (`python scripts/render_2d_blueprint.py ...`), показываем пользователю и получаем явное подтверждение.
     **ТОЛЬКО ПОСЛЕ ОДОБРЕНИЯ**: переходим к финальному 3D-моделированию и нарезке.

2. **Hardware-First: Проверка AMS, калибровки PA и влажности перед нарезкой**:
   - Перед сборкой `.3mf` проверяем реальные катушки и индекс влажности в AMS через `python scripts/bambu_p1s_client.py status` (учетные данные берутся только из `.env`; в Bambu MQTT `5 = Grade A` сухо, `1–2 = Grade D–E` сыро -> сушить PETG при `65 °C`; слоты с `cali_idx == -1` отдают дефолтный `k = 0.02`, поэтому в `filament_start_gcode` прописывается явный `M900 K0.035` для `0.4 мм` и `M900 K0.024` для `0.6 мм`).

3. **Защита полостей и FDM-технологичность (Cavity-Safe & Self-Supporting Design)**:
   - **Keep-Out Cavity Subtracted Last**: при моделировании полых корпусов, стаканов и резьбовых втулок внутреннее ядро полости всегда вычитается **последней операцией** (`finalize_hollow_part`), исключая перекрытие канала внешними фасками и кольцами.
   - **Запрет Voxel Remesh для полых и точных деталей**: для лечения CAD-моделей, стаканов, защелок и резьб используется **только** `blender_mesh_tools.py surgical-heal` (`MANIFOLD` boolean). `Voxel Remesh` допустим исключительно для сплошной AI-органики с авто-лимитом `<= 250k` полигонов.
   - **Никаких висящих 90° полок и замурованных поддержек**: внешние расширения оформляются фасками `<= 45°`, горизонтальные отверстия `Ø > 6 мм` — каплевидным профилем (`Teardrop`), закрытые полости — сводом `<= 45°` и флагом `support_on_build_plate_only = "1"`.

4. **Аналитическая чистота геометрии (No-Raster for CAD Geometry)**:
   - Геометрические узоры, резьбы, пазы, фаски и текст строятся строго аналитически (`build123d`, `shapely.set_precision(geom, 0.001)`, `cylinder_projector.py`). Растровая трассировка (`cv2.findContours`) запрещена.

5. **Обязательный DFM-аудит, VLM-самопроверка 6-видового рентгена и CLI-проверка G-code без предупреждений**:
   - Каждая модель проходит `python scripts/dfm_validator.py --nozzle <0.4|0.6>` (единое связное тело `bodies == 1`, Z-непрерывность полостей, толщина стенок под выбранное сопло `>= 0.40/0.84 мм` для `0.4 мм` или `>= 0.60/1.24 мм` для `0.6 мм`, зона резака `18 × 28 мм`, запрет `Grid` инфилла и `0%` Aux-вентилятора для PETG).
   - Для многодетальных сборок и деталей `> 256 мм` используется `scripts/assembly_core.py` (проверка B-rep коллизий `verify_assembly`, авто-распил с замками «ласточкин хвост» `split_part_with_butterfly_joints`, а для ответственных посадок/резьб — 5-минутные **Fit-Check купоны** `create_fit_check_coupon`).
   - Перед выдачей результата агенты обязаны **визуально прочитать** `*_2D_BLUEPRINT.png` / `*_QA_SHEET.png` через `read_file` и убедиться в отсутствии зеркального текста, заглушек полостей и пересечения зоны резака `18 × 28 мм`.
   - В `Metadata/project_settings.config` синхронизируются 3 ключа системного профиля (`print_settings_id`, `process_settings_id`, `default_print_profile`), а типы значений строго соответствуют C++ схеме Bambu Studio (`str` и `list[str]`).
   - В `<metadata key="plater_name">` и `Title` внутри `.3mf` **строго запрещены** символы `<>:/\|?*"` (включая вертикальную черту `|`), иначе Bambu Studio выбрасывает модальную ошибку `Недопустимое имя`.
   - Сборка завершается фоновой проверкой `bambu-studio.exe --slice 0` + глубоким аудитом `scripts/gcode_inspector.py` (обязательный `return_code == 0`, отсутствие `warning_message`, наличие `M900 K...` и `Aux Fan == 0` для PETG) и генерацией 6-видовой QA-карты.

6. **Изоляция задач и Zero Clutter (Чистота папки `output/`)**:
   - Все рабочие скрипты, исходники `.stl`/`.step`, отдельные пластины, кэш `.gcode.3mf`, промежуточные чертежи и таблицы создаются строго внутри `projects/<slug>/` (`python scripts/project_manager.py init --name <slug>`).
   - В `scripts/` хранится только чистая библиотека ядра.
   - В `output/`:
     - для **одиночной модели** — ровно один готовый `<name>.3mf` и `<name>_QA_SHEET.png` в `output/renders/`;
     - для **многопластинного инженерного проекта** — отдельная чистая папка `output/<slug>/`, где лежат **ТОЛЬКО финальные пользовательские файлы** (по одному сводному `.3mf` на каждое используемое сопло + итоговый PDF инструкции/раскроя с понятной нумерацией `01_`, `02_`, ...), и ровно один сводный `<slug>_QA_SHEET.png` в `output/renders/` (никаких десятков промежуточных пластин и рендеров в `output/`).

@[01_printability_rules.md](.agents/rules/01_printability_rules.md)
@[02_bambu_hardware_rules.md](.agents/rules/02_bambu_hardware_rules.md)

---

## 🧩 Навыки (`.agents/skills/`)

| Скилл | Назначение | Ключевой скрипт |
| :--- | :--- | :--- |
| **`cad-modeling`** | Твердотельный CAD (`build123d`), полости, Teardrop-отверстия, посадки и резьбы | `scripts/cad_core.py`, `scripts/cylinder_projector.py` |
| **`assembly-and-joinery`** | Многодетальные сборки, коллизии, CoG, распил `>256 мм`, Gridfinity, `bd_warehouse`, Fit-Check купоны | `scripts/assembly_core.py` |
| **`reverse-engineering`** | Фото-в-CAD через лист A4 ArUco (`10 px/мм`), замеры штангенциркулем и `0.6 мм` трафареты | `scripts/reverse_engineer.py` |
| **`dfm-printability-audit`** | Z-анализ полостей на пробки, толщина стенок (`0.4 / 0.6 мм`), потолки и манифолд-контроль | `scripts/dfm_validator.py` |
| **`blender-mesh`** | Хирургическое лечение сетки (`surgical-heal`), органика (`remesh`), оболочки (`hollow-shell`) | `scripts/blender_mesh_tools.py` |
| **`visual-inspection`** | 2D чертежи согласования + 6-видовой студийный QA (с разрезом полости и картой навесов) | `scripts/render_2d_blueprint.py`, `scripts/render_visual_qa.py` |
| **`bambu-slicer`** | Умная ориентация, AMS-слоты, `--dual` PLA/PETG интерфейс, `gcode_inspector` и CLI `--slice 0` | `scripts/bambu_project_builder.py`, `scripts/gcode_inspector.py`, `scripts/auto_orienter.py` |
| **`filament-presets`** | Откалиброванные профили (`Black PETG-HF 240°C/75°C`, PLA/PLA+, PETG Rapid), `M900` PA (`0.4/0.6 мм`), мосты и влажность AMS | `profiles/*.json` |
| **`bambu-live-sync`** | Телеметрия P1S (MQTT 8883), камера RTSP, SD-карта / FTPS (990) и подтверждаемый старт печати | `scripts/bambu_p1s_client.py` |
| **`ai-3d-generation`** | Генерация органики в ComfyUI (`Trellis 2 1024` + `Hunyuan3D 2.1` + `Part`) и барельефы/литофаны | `scripts/comfy_3d_client.py`, `scripts/relief_generator.py` |

---

## 📁 Структура папок

- `work/`: Входящие файлы пользователя (`.stl`, `.3mf`, `.step`, референсы).
- `projects/<slug>/`: Изолированные рабочие пространства проектов (`src/`, `models/`, `plates/`, `docs/`, `previews/`).
- `output/`: **ТОЛЬКО финальные файлы для пользователя** (одиночный `<name>.3mf`, либо чистая папка проекта `output/<slug>/` со сводными `.3mf` по соплам и итоговыми PDF) + сводные `*_QA_SHEET.png` в `output/renders/`.
- `models/`: Эталонные модели ядра.
- `profiles/`: Откалиброванные JSON-профили пластиков.
- `scripts/`: Чистые модульные утилиты автономного пайплайна.
