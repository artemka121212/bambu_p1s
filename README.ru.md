[🇬🇧 English](README.md) | 🇷🇺 **Русский**

# Bambu Lab P1S и X2D — AI-агент для 3D-печати и инженерии

Превращает любого AI-ассистента (**Claude Code**, **OpenAI Codex**, **Cursor** или **Antigravity**) в автономного инженера 3D-печати для **Bambu Lab P1S** и **Bambu Lab X2D**.

Просто опишите нужную деталь своими словами — или положите готовый `.stl`, `.step` или `.3mf` в папку `work/` — и агент сам смоделирует или починит геометрию, проверит её на ошибки печати (закрытые отверстия, тонкие стенки, нависания), покажет визуальное превью на согласование и соберёт проверенный `.3mf`-файл для Bambu Studio.

**На 100% оффлайн и приватно:** без ключей принтера, без телеметрии и без облачных сервисов.

---

## Быстрый старт за 3 шага

### 1. Скачайте репозиторий
```bash
git clone https://github.com/artemka121212/bambu_p1s.git
cd bambu_p1s
```

### 2. Откройте папку в AI-ассистенте и запустите установку в 1 запрос
Откройте эту папку в **Claude Code**, **OpenAI Codex**, **Cursor** или **Antigravity** и напишите:

> *«Установи и настрой этого 3D-агента для Bambu на моём компьютере.»*

Агент сам прочитает [`AGENTS.md`](AGENTS.md) / [`CLAUDE.md`](CLAUDE.md), запустит диагностику [`scripts/setup_doctor.py`](scripts/setup_doctor.py) (работает на стандартном Python без библиотек), проверит **Python 3.11+**, **Git**, **Bambu Studio `2.9.2+`**, **Blender `5.2+`** и опциональный **OrcaSlicer `2.5+`**, предложит доустановить всё недостающее и проверит работу автотестами.

### 3. Просто напишите агенту, что нужно напечатать
Общайтесь обычным языком — или положите файл в `work/` и скажите, что с ним сделать:

| Задача | Пример запроса агенту |
| :--- | :--- |
| **Спроектировать новую деталь** | *«Сделай настенный кронштейн под роутер 140 × 35 мм с отверстиями под винты M4. Сначала покажи 2D-чертёж, потом нарежь для P1S под PLA.»* |
| **Починить и нарезать STL** | *«Почини `work/part.stl`, проверь, нет ли слишком тонких стенок под сопло 0.4 мм, и собери готовый `.3mf` для PETG.»* |
| **Сделать органайзер** | *«Сделай контейнер Gridfinity 2×3 с 3 секциями и скруглённым дном, нарежь под P1S и сопло 0.6 мм.»* |
| **Разделить крупную деталь** | *«Деталь `work/shelf.stl` шириной 320 мм не влезает на стол. Разрежь её на части с замками «ласточкин хвост» и разложи по пластинам для P1S.»* |
| **Скопировать реальную деталь по фото** | *«Сгенерируй калибровочный лист ArUco, чтобы я сфотографировал сломанное крепление и мы перевели его в CAD.»* |
| **Двухсопловые поддержки на X2D** | *«Нарежь `work/overhang_part.step` для Bambu X2D в PETG с отрывным интерфейсом поддержек из PLA (`--dual`).»* |

---

## Куда складывать и где забирать файлы

- **`work/`** — кладите сюда исходные `.stl`, `.step`, `.3mf` и фото-референсы.
- **`output/`** — здесь появляются готовые, проверенные `.3mf` и 6-видовые картинки-превью (`output/renders/`).
- **`projects/`** — рабочая папка, куда агент складывает промежуточные скрипты и черновики (игнорируется git).

---

## Как это работает под капотом

```
Ваш запрос или файл в work/
   │
   ├─► Параметрический CAD и сборки (build123d, резьбы, Gridfinity, openGrid, фото-в-CAD с ArUco)
   │
   ├─► 2D-чертёж и DFM-аудит (manifold, Z-срезы полостей, кратность стенок, нависания и габариты стола)
   │
   ├─► Лечение сетки и 6-видовой QA (быстрый manifold3d / Blender 5.2 surgical-heal + разрезы)
   │
   ├─► CLI-нарезка Bambu Studio 2.9.2 (P1S и X2D) + аудит G-code и опциональная пост-обработка
   │
   └─► Готовый .3mf + визуальный QA-лист в output/
```

- **Четыре специализированные роли ([`.agents/`](.agents/)):** `cad_engineer`, `blender_sculptor`, `visual_inspector` и `print_slicer` следят за герметичностью сетки, правильным вычитанием полостей, кратностью стенок (`0.42 / 0.62 мм`) и обязательными проверками перед нарезкой.
- **Поддержка Bambu Lab P1S и X2D:** по умолчанию настроен под **P1S** (`256 × 256 × 250 мм` по Z, зона резака `18 × 28 мм`), а с флагом `--printer x2d` работает с **X2D** (`256 × 256 × 260 мм` / `235.5 × 256 × 256 мм` для двух сопел, нулевая продувка на `--dual`, активная камера `65 °C`).
- **Проверка через Bambu Studio `2.9.2` и OrcaSlicer `2.5+`:** каждый `.3mf` проходит реальную консольную нарезку (`--slice 0`) и аудит G-code (`gcode_inspector.py`); опциональный `gcode_postprocess.py` поддерживает `brick-layers` (`--sine-infill`), `zaa`, `non-planar-ironing`, `layer-rescue`, `inject-pause` и `fuzzy-band`.

---

## Готовые профили пластиков (опциональный раздел)

Агент сразу работает со стандартными профилями **Bambu PLA** и **Bambu PETG**, а также включает набор готовых JSON-пресетов для популярных сторонних пластиков (PLA+, PLA Matte, Rapid PETG, PETG Pro, ASA/ABS, TPU 95A). Вы можете в любой момент добавить или подправить профили под свой пластик в папке [`profiles/`](profiles/):

- **Каталог профилей и заметки по схеме Bambu Studio 2.9.2:** [`profiles/README.md`](profiles/README.md)
- **Справочник по сторонним пластикам (DeepLee и ELEGOO):** [`profiles/DEEPLEE_ELEGOO_GUIDE.md`](profiles/DEEPLEE_ELEGOO_GUIDE.md)
- **Матрица настроек Rapid PETG под 4 сопла:** [`deeplee_rapid_black_petg/README.ru.md`](deeplee_rapid_black_petg/README.ru.md)

---

## Для продвинутых пользователей (ручная установка и CLI)

### Ручная установка
```bash
# 1. Проверить окружение (Python 3.11+, Git, Bambu Studio, Blender, опционально OrcaSlicer)
python scripts/setup_doctor.py

# 2. Автоматически создать .venv, установить requirements.txt и прописать пути программ в .env
python scripts/setup_doctor.py --install-python-env

# 3. Опционально: установить недостающие программы через winget (Windows) или brew (macOS)
python scripts/setup_doctor.py --install-missing-apps --confirm-install
```

### Примеры прямого запуска из терминала
```bash
# DFM-аудит эталонного кронштейна из репозитория
python scripts/dfm_validator.py models/demo_p1s_mounting_bracket.stl

# Неразрушающее лечение сетки и 6-видовой QA-лист
python scripts/blender_mesh_tools.py surgical-heal models/demo_p1s_mounting_bracket.stl projects/demo/models/healed.stl
python scripts/render_visual_qa.py models/demo_p1s_mounting_bracket.stl output/renders

# Сборка и CLI-проверка P1S .3mf (PLA или PETG, сопло 0.4 или 0.6 мм)
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material bambu_pla --nozzle 0.4 --mode precision
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --material bambu_petg --nozzle 0.6 --mode mechanical

# Сборка и CLI-проверка двухсоплового проекта для X2D с отрывными поддержками
python scripts/bambu_project_builder.py models/demo_p1s_mounting_bracket.step --printer x2d --material bambu_petg --dual

# Полный набор оффлайн-автотестов (62 теста, включая реальную CLI-нарезку Bambu Studio)
pytest -v
```

### Структура репозитория

| Папка | Содержимое |
| :--- | :--- |
| `AGENTS.md`, `CLAUDE.md` | Инструкции для AI-агента и сценарий установки в 1 запрос |
| `.agents/` | Роли агентов (`cad_engineer`, `blender_sculptor`, `visual_inspector`, `print_slicer`), правила и навыки |
| `scripts/` | Установщик `setup_doctor`, CAD и сборки, DFM-валидатор, `manifold3d`/Blender 5.2 и QA-рендер, сборщик под Bambu Studio `2.9.2`, инспектор и пост-обработка G-code |
| `profiles/` | Базовые схемы Bambu Studio `02.09.02.65` (P1S и X2D) и опциональные пресеты пластиков |
| `models/` | Эталонный параметрический пример (`demo_p1s_mounting_bracket.{step,stl,3mf}`) |
| `tests/` | Набор автотестов `pytest` (`62` оффлайн-теста в 5 модулях) |
