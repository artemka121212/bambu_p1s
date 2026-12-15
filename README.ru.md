[🇬🇧 English](README.md) | 🇷🇺 **Русский**

# Bambu Lab P1S — Инженерный стек CAD, DFM и нарезки

Параметрический CAD (`build123d` + `bd_warehouse`), послойный DFM-контроль полостей (`dfm_validator.py`), лечение сеток через Blender `MANIFOLD`, CLI-проверенная сборка `.3mf` под **Bambu Studio `2.9.2`**, пост-обработка G-code, локальный ComfyUI 3D (`Trellis 2` / `Hunyuan3D 2.1`) и локальная телеметрия/управление для **Bambu Lab P1S + AMS / AMS 2 Pro** (работает параллельно с Bambu Handy и OrcaSlicer `2.5+`).

> **Профили и справочники:**
> - **Обновлённый профиль Rapid PETG под BS 2.9.2 (что, как и почему):** [`profiles/petg_rapid_black_bs29_v2.json`](profiles/petg_rapid_black_bs29_v2.json) · [`profiles/README.md`](profiles/README.md)
> - **Справочник DeepLee / ELEGOO Rapid PETG (`0.2 / 0.4 / 0.6 / 0.8 мм`):** [`deeplee_rapid_black_petg/README.ru.md`](deeplee_rapid_black_petg/README.ru.md)
> - **Удалённая сушка в AMS 2 Pro:** [`ams_drying/README.md`](ams_drying/README.md)

---

## Основные модули

1. **Параметрический CAD и сборки ([`scripts/cad_core.py`](scripts/cad_core.py), [`scripts/assembly_core.py`](scripts/assembly_core.py), [`scripts/reverse_engineer.py`](scripts/reverse_engineer.py))**
   - Аналитические тела в `build123d` (вычитание полостей последним шагом), самонесущие отверстия `Teardrop`, зенковки с жертвенным слоем, посадки под вплавляемые гайки, карманы под магниты/гайки (`--pause-at-z`), защёлки и print-in-place шарниры 45°.
   - Проверка сборок `verify_assembly` (B-rep коллизии + зазоры `cKDTree` + центр тяжести), распил деталей `> 256 мм` на замки «ласточкин хвост», `Gridfinity` / `openGrid`, авто-раскладка с обходом зоны резака `18 × 28 мм` и реверс-инжиниринг по фото с ArUco.

2. **DFM-аудит, ремонт сеток и визуальный QA ([`scripts/dfm_validator.py`](scripts/dfm_validator.py), [`scripts/blender_mesh_tools.py`](scripts/blender_mesh_tools.py), [`scripts/render_visual_qa.py`](scripts/render_visual_qa.py))**
   - Z-сканирование сечений через `shapely` выявляет запломбированные каналы, замкнутые пустоты, неслитые оболочки и стенки тоньше кратности сопла (`0.42 / 0.62 мм`); автоматически включает `support_on_build_plate_only = 1` для полых деталей.
   - Неразрушающий `surgical-heal` через `MANIFOLD` сохраняет резьбы и CAD-грани; `render_2d_blueprint.py` и `render_visual_qa.py` строят 2D-разрезы и 6-видовой QA-лист.

3. **Нарезка под Bambu Studio `2.9.2` и аудит G-code ([`scripts/bambu_project_builder.py`](scripts/bambu_project_builder.py), [`scripts/gcode_inspector.py`](scripts/gcode_inspector.py))**
   - Строгая C++ JSON-схема (`02.09.02.65`, скаляры `str`, массивы `list[str]`) для сопел `0.2 / 0.4 / 0.6 / 0.8 мм`: охлаждение `consistent_surface` (равномерный глянец без полос), глажка интерфейса поддержек (`--support-ironing`), нативные мосты зенковок (`--counterbore-bridging partiallybridge|sacrificiallayer`), процедурный fuzzy skin (`perlin`, `voronoi`, `billow`, `ridgedmulti`, `ripple`), `--alternate-extra-wall`, `seam_placement_away_from_overhangs`, `--scarf-seam`, `--ironing`, `--dual` PLA/PETG интерфейс поддержек, явный `M900 K...`, обязательный `Aux Fan = 0%` для PETG и нативные метаданные сушки AMS 2 Pro.
   - Обязательная проверка через `bambu-studio.exe --slice 0` и аудит G-code (`M900`, `M106 P2`, зона резака, смены филамента, паузы, короткие слои, мосты).

4. **Пост-обработка G-code ([`scripts/gcode_postprocess.py`](scripts/gcode_postprocess.py))**
   - Работает с `.gcode` и `.gcode.3mf` (с пересчётом `Metadata/plate_*.gcode.md5`):
     - `brick-layers` (+ опция `--sine-infill`) — смещённые на полслоя внутренние стенки и синусоидальное заполнение для роста Z-прочности.
     - `zaa` — субслойный Z Anti-Aliasing на пологих склонах против «лесенки».
     - `non-planar-ironing` — непланарная глажка пологих верхних поверхностей с проверкой клиренса сопла P1S.
     - `layer-rescue` — восстановление печати строго через `G28 X Y` без хоминга Z.
     - `inject-pause` (`M400 U1`) и зональный `fuzzy-band`.

5. **Локальная телеметрия P1S, учёт катушек и оффлайн-детектор брака ([`scripts/bambu_p1s_client.py`](scripts/bambu_p1s_client.py), [`scripts/spool_ledger.py`](scripts/spool_ledger.py))**
   - Локальные MQTT (8883) и Implicit FTPS (990): слоты и влажность AMS (`5 = Grade A .. 1 = Grade E`), камера TLS/RTSP, `inspect-3mf`, `preflight` с проверкой сопла, подтверждаемый `start-print`, `skip` (`skip_objects`) и сушка AMS 2 Pro (`dry` / `dry-stop`).
   - Замкнутый `watch`: контроль HMS, пауз, остывания стола PEI (`< 40 °C`), опциональный локальный оффлайн-детектор «спагетти» (`--spaghetti-watch`, OpenCV или пользовательская ONNX-модель), автоматическое списание потраченного пластика (полное или пропорциональное при срыве) в `spool_ledger.py` и журнал печати.
   - `spool_ledger.py` поддерживает учёт не-RFID катушек и резервов, расчёт бюджета на очередь пластин, историю печатей и экспорт/импорт NFC-схемы `OpenTag3D`.

---

## Быстрый старт

1. Скопируйте `.env.example` в `.env` и заполните локальные данные принтера (`BAMBU_IP`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE`) и пути к инструментам (`BLENDER_EXE`, `BAMBU_STUDIO_EXE`, опционально `ORCA_SLICER_EXE` / `COMFYUI_*`).
2. Запускайте команды из корня репозитория:

```powershell
# Проверить катушки, PA-статус и индекс влажности AMS
python scripts/bambu_p1s_client.py status

# Проверить геометрию и внутренние полости
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# Собрать и проверить .3mf с профилем Rapid PETG под Bambu Studio 2.9.2
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material petg_rapid_bs29 --nozzle 0.6 --mode mechanical --ams-slot 1 --scarf-seam contour

# Пост-обработка G-code (BrickLayers + синусоидальное заполнение, ZAA, непланарная глажка, Layer Rescue)
python scripts/gcode_postprocess.py brick-layers output/part.gcode.3mf --sine-infill
python scripts/gcode_postprocess.py zaa output/part.gcode.3mf
python scripts/gcode_postprocess.py non-planar-ironing output/part.gcode.3mf
python scripts/gcode_postprocess.py layer-rescue output/part.gcode.3mf --resume-z 12.4

# Наблюдение за печатью с оффлайн-детектором спагетти и автосписанием катушки
python scripts/bambu_p1s_client.py watch --file output/part.gcode.3mf --ams-mapping 0 --snapshot-first-layer --spaghetti-watch

# Запустить автотесты (включая реальную проверку нарезки CLI Bambu Studio)
pytest -v tests/test_studio_pipeline.py
```

---

## Структура репозитория

| Папка | Содержимое |
| :--- | :--- |
| `scripts/` | CAD, сборки, DFM, ремонт Blender, сборщик под Bambu Studio `2.9.2`, пост-обработка/инспектор G-code, калибровка, ComfyUI 3D, клиент P1S и учёт катушек |
| `profiles/` | Откалиброванные JSON-профили (включая `petg_rapid_black_bs29_v2.json` и `deeplee_petg_rapid.json`), базовая схема P1S `02.09.02.65` и шаблон `spools.example.json` |
| `deeplee_rapid_black_petg/` | Двуязычный справочник по профилю DeepLee / ELEGOO Rapid PETG Black (`0.2 / 0.4 / 0.6 / 0.8 мм`) |
| `ams_drying/` | Протокол MQTT и пресеты удалённой сушки в AMS 2 Pro |
| `models/` | Эталонный параметрический пример (`demo_p1s_mounting_bracket`) |
| `tests/` | Набор автотестов `pytest` (`test_studio_pipeline.py`) |
| `.agents/` | Роли агентов, правила печати/железа, навыки и шаблоны ComfyUI |
