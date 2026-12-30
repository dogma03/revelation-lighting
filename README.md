# Revelation · Подсветка клавиатур

Синхронизация RGB с палитрой, экраном или обоями. Зависимости — `services`.

Для отдельных функций в Arch Linux используются пакеты `openrgb grim python-pillow`.

Это самостоятельный репозиторий модуля для Revelation Control. Скопируй его в каталог с репозиториями под именем `revelation-lighting`. После установки Control выполни из корня модуля

```bash
~/.local/bin/revelation install --source "$(dirname "$PWD")" lighting
~/.local/bin/revelation start
```

Менеджер собирает зафиксированную в Git версию. В локальном режиме используется HEAD. Для обновления и удаления доступны `revelation update lighting` и `revelation remove lighting`. Другие модули могут требовать этот компонент. Список зависимостей показывает `revelation status`.

## Устройство модуля

В `module.json` хранится контракт версии 1. Точка входа — `LightingModule.qml`. Содержимое `profile/` попадает в общий профиль Quickshell только после выбора модуля. Изменения в контракте требуют обновления каталога в репозитории Control.

Исходная версия выделена из `dogma03/sandy-shell` на коммите `de6e0cf`. Там сохранена история до разделения.
