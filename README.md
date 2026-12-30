# Revelation · Подсветка клавиатур

Синхронизация RGB с палитрой, экраном или обоями. Зависимости — `services`.

Для отдельных функций в Arch Linux используются пакеты `openrgb grim python-pillow`.

## Установка без Control

Для начала нужны Git и Python 3.12 или новее. Запусти из клона этого репозитория в сеансе Wayland с Quickshell.

```bash
./install.sh --plan
./install.sh
~/.local/bin/revelation start
```

Для установки без сети положи рядом `revelation-core` и `revelation-services` и выполни `./install.sh --offline`. При отдельном клоне с GitHub установщик получает недостающие зависимости по хешам из `install.sh` у владельца `origin`. Для другого источника задай `REVELATION_SOURCE` с путём к папке репозиториев или адресом вида `https://github.com/dogma03`.

Обычная установка выполняется от пользователя. На Arch Linux `./install.sh --deps` дополнительно предложит установить пакеты через sudo и pacman, включая Rust с Cargo. Для локальных модулей используется последний коммит. Повторный запуск обновляет модуль и его зависимости, сохраняя другие выбранные компоненты. Для переноса старого цельного профиля сначала проверь `./install.sh --migrate --plan`. Вариант `--migrate` заменит его этим набором. Для возврата выполни `~/.local/bin/revelation rollback` и снова `~/.local/bin/revelation start`.

## Настройки

Открой [пример lighting.toml](profile/defaults/lighting.toml) или редактируй свою копию. Изменения подхватываются после сохранения. При ошибке сохраняются рабочие значения.

```bash
~/.local/bin/revelation config edit lighting
~/.local/bin/revelation config check lighting
```

Общие параметры находятся в `common.toml`. Команда `revelation config show lighting` выводит действующие значения, `revelation config apply lighting` повторно применяет все указанные поля. Обновление сохраняет файлы пользователя. Удаление через `revelation remove lighting` доступно, пока модуль не нужен другим компонентам.

## Подключение

Для синхронизации с обоями задай в `lighting.toml` значения `enabled = true` и `source = "wallpaper"`. Для совместимых устройств доступен SDK OpenRGB. Для поддерживаемых USB-контроллеров предусмотрены отдельные драйверы. Графические настройки также доступны в Control, в разделе «Подсветка клавиатур». Источник «Обои» использует сохранённый файл.

Если для ASUS TUF ITE51368 нужны права, отдельно выполни `./install-access.sh`. Скрипт проверяет устройство до вызова sudo и регистрирует правило udev для контроллера. Установка модуля не записывает правила udev и не меняет BIOS.

Для автономных тестов с подменой устройств и SDK нужны Python и Pillow.

```bash
python3 -IB -m unittest discover -s tests
```

## Устройство модуля

В `module.json` хранится контракт версии 1. Точка входа — `LightingModule.qml`. Содержимое `profile/` попадает в общий профиль Quickshell только после выбора модуля. Для общего выпуска обнови каталог и установщики командой `tools/repos.py commit` в репозитории Control.

Исходная версия выделена из [dogma03/Revelation-shell](https://github.com/dogma03/Revelation-shell) на коммите `de6e0cf`. Там сохранена история до разделения.
