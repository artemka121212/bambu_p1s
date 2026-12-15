# Удалённый запуск сушки в AMS 2 Pro (Bambu Lab P1S)

Эта папка содержит описание и справочник по запуску, контролю и остановке сушки филамента в **AMS 2 Pro** через локальный стек и диалог с AI-агентом.

---

## 1. Как запускать сушку через чат с агентом

Достаточно написать агенту в свободной форме, например:
* `запусти сушку в АМС` *(по умолчанию запустится режим PETG: 65 °C, 6 часов, с вращением катушек)*
* `включи сушку в АМС для PLA на 4 часа`
* `поставь сушку 60 градусов на 5 часов`
* `поставь сушку без вращения катушек` *(если пруток оставлен в экструдере)*
* `какой статус сушки в АМС?`
* `останови сушку в АМС`

Агент:
1. Проверит текущую телеметрию (`status`) — состояние принтера, температуру в AMS, влажность (`1..5 -> Grade E..A`), текущий `dry_time` и положение прутка (`tray_now`).
2. Убедится, что печать не активна (`gcode_state` не `RUNNING`/`PAUSE`/`PREPARE`) и при включённом вращении катушек нить выгружена (`tray_now == "255"`).
3. Выполнит команду через [`scripts/bambu_p1s_client.py`](../scripts/bambu_p1s_client.py) и подтвердит по обратной телеметрии, что `dry_time` запустился (или обнулился при остановке).

---

## 2. Пресеты сушки (AMS 2 Pro, потолок `65 °C`)

| Пресет (`--preset`) | Температура (`--temp`) | Охлаждение (`--cooling-temp`) | Длительность (`--hours`) | Назначение |
| :--- | :---: | :---: | :---: | :--- |
| `pla` | `50 °C` | `40 °C` | `4 ч` | PLA / PLA+ |
| `petg` *(по умолчанию)* | `65 °C` | `45 °C` | `6 ч` | PETG / PETG-HF / PETG Rapid |
| `tpu` | `55 °C` | `40 °C` | `6 ч` | TPU (сушить в AMS, но **печатать только с внешнего держателя**, не через подачу AMS!) |
| `abs` | `65 °C` | `45 °C` | `6 ч` | ABS |
| `asa` | `65 °C` | `45 °C` | `6 ч` | ASA |
| `pa` | `65 °C` | `45 °C` | `8 ч` | PA / нейлон (ограничено потолком 65 °C у AMS 2 Pro) |

> **Примечание:** Прошивка требует температуру сушки не ниже `45 °C` (для AMS HT предел до `85 °C`, для AMS 2 Pro — `65 °C`).

---

## 3. Прямые CLI-команды

Все команды используют параметры подключения из `.env` (`BAMBU_IP`, `BAMBU_SERIAL`, `BAMBU_ACCESS_CODE`):

```powershell
# Проверить статус принтера, температуру, влажность и остаток сушки (dry_time)
python scripts/bambu_p1s_client.py status

# Запустить сушку по пресету (например, PETG: 65°C, 6 ч, охлаждение 45°C)
python scripts/bambu_p1s_client.py dry --preset petg --confirm-user-approved

# Запустить сушку с автоматической выгрузкой прутка из экструдера перед вращением катушек
python scripts/bambu_p1s_client.py dry --preset petg --auto-unload --confirm-user-approved

# Запустить сушку с произвольными параметрами
python scripts/bambu_p1s_client.py dry --temp 60 --hours 4 --cooling-temp 45 --confirm-user-approved

# Запустить сушку без вращения катушек (если филамент загружен в экструдер)
python scripts/bambu_p1s_client.py dry --preset petg --no-rotate --confirm-user-approved

# Остановить активную сушку
python scripts/bambu_p1s_client.py dry-stop --confirm-user-approved
```

---

## 4. Техническая схема и обязательные условия

1. **Питание AMS 2 Pro:** должен быть подключён внешний блок питания **24V 4A** (от шины принтера нагреватель сушилки не запускается).
2. **Режим принтера P1S:** на актуальных прошивках управление по локальному MQTT требует включённых **LAN Only Mode + Developer Mode** (*Настройки принтера → Сеть → LAN Only Mode → Developer Mode*). Если они выключены, принтер возвращает ошибку **`err_code: 84033543`** (*MQTT Command Verification Failed*) и игнорирует команду.
3. **MQTT-протокол (`device/<SERIAL>/request`, порт `8883`):**
   ```json
   {
     "print": {
       "sequence_id": "1",
       "ams_id": 0,
       "command": "ams_filament_drying",
       "mode": 1,
       "temp": 65,
       "cooling_temp": 45,
       "duration": 6,
       "humidity": 0,
       "rotate_tray": true
     }
   }
   ```
   * `mode: 1` — старт, `mode: 0` — стоп.
   * `duration` — время в **целых часах**, а в ответе телеметрии `ams.ams[0].dry_time` возвращается остаток в **минутах**.
   * `rotate_tray: true` безопасно только при выгруженном филаменте (`ams.tray_now == "255"`). В `bambu_p1s_client.py` эта проверка выполняется автоматически перед отправкой команды.
4. **Доступ вне домашней сети:** для запуска с телефона/ноутбука из другой сети достаточно подключиться к этому ПК по **Tailscale / WireGuard** (SSH/RDP или Subnet Router на домашнюю подсеть), чтобы команды выполнялись в той же локальной сети, где находится `BAMBU_IP`.

---

## 5. Связанные файлы стека

* Клиент MQTT/FTPS/камеры: [`scripts/bambu_p1s_client.py`](../scripts/bambu_p1s_client.py)
* Навык агента: [`.agents/skills/bambu-live-sync/SKILL.md`](../.agents/skills/bambu-live-sync/SKILL.md)
* Профиль агента телеметрии: [`.agents/agents/printer_telemetry.md`](../.agents/agents/printer_telemetry.md)
