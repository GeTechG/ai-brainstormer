# brainstormer

Плагин **`ai-brainstorm`** для Claude Code, Codex, opencode и Antigravity
добавляет два скилла для совместной работы моделей.

- **`ai-brainstorm`** помогает проверить план, выбрать направление или
  исследовать тему. Участники работают в отдельных сессиях. В итоговый
  ответ попадают основания решения, расхождения и открытые вопросы.
- **`ai-review`** запускает независимое ревью изменений или аудит проекта.
  Текущая сессия проверяет замечания, исправляет подтверждённые ошибки
  или оспаривает их по коду. Можно запросить только отчёт.

## Что внутри

```
brainstormer/                          ← общий корень маркетплейса
├── .agents/plugins/
│   └── marketplace.json               ← манифест маркетплейса Codex
├── .claude-plugin/
│   └── marketplace.json               ← манифест маркетплейса
├── plugins/
│   └── ai-brainstorm/
│       ├── .antigravity-plugin/
│       │   └── plugin.json            ← манифест плагина Antigravity
│       ├── .codex-plugin/
│       │   └── plugin.json            ← манифест плагина Codex
│       ├── .claude-plugin/
│       │   └── plugin.json            ← манифест плагина
│       ├── hooks.json                 ← Stop-хук стоп-гейта ai-review для Antigravity (выключен по умолчанию)
│       ├── hooks/
│       │   └── hooks.json             ← Stop-хук стоп-гейта ai-review для Claude Code и Codex (выключен по умолчанию)
│       ├── opencode/
│       │   └── ai-review-stop-gate.js ← тот же стоп-гейт для opencode (API плагинов v1 и v2)
│       └── skills/
│           ├── ai-brainstorm/
│           │   ├── SKILL.md           ← рабочий процесс оркестратора штурма
│           │   ├── scripts/
│           │   │   └── run_round.py   ← параллельный запуск CLI, сессии, таймауты
│           │   └── references/
│           │       ├── joint-research.md
│           │       ├── prompt-templates.md
│           │       ├── runner.md
│           │       └── symmetric-deliberation.md
│           └── ai-review/
│               ├── SKILL.md           ← рабочий процесс ответчика (использует тот же run_round.py)
│               ├── scripts/
│               │   └── stop_gate.py   ← опциональный стоп-гейт: ревью каждого хода с правками
│               └── references/
│                   ├── dual-diff-mode.md
│                   ├── findings.schema.json ← JSON-схема ответа судьи (форсится CLI)
│                   ├── full-codebase-mode.md
│                   ├── review-prompts.md
│                   ├── runner-and-schema.md
│                   └── stop-gate.md
├── install-opencode.sh                ← установка скиллов и плагина стоп-гейта в opencode
└── README.md
```

> `ai-review` переиспользует `run_round.py` из скилла `ai-brainstorm` — отдельной
> копии раннера нет.

## Архитектура: кто где

- **Скиллы `ai-brainstorm` и `ai-review` работают в Claude Code, Codex,
  opencode и Antigravity.** Установившая плагин живая сессия управляет процессом.
- **`claude`, `codex`, `opencode` и `agy` (Antigravity) — участники.** Скилл
  запускает их как отдельные headless CLI-сессии (`claude -p`, `codex exec`,
  `opencode run`, `agy -p`). Их **не нужно** никуда «устанавливать» как плагин —
  нужно лишь, чтобы нужные CLI были установлены и залогинены в системе.
- В `ai-brainstorm` текущая сессия координирует работу и пишет итог.
  В `ai-review` она же вносит исправления. Участники CLI получают задачу
  только на чтение.
- У Codex судья ревью запускается в песочнице `read-only`, в штурме
  действуют настройки пользователя. У Claude включён `dontAsk` и отключены
  инструменты редактирования и делегирования. У opencode используется
  агент `plan`, у Antigravity запрещён `write_file(*)`. Эти меры не дают
  общей гарантии изоляции команд и MCP.
- Раннер сравнивает HEAD, индекс и содержимое изменённых и новых файлов
  до и после раунда. При расхождении проверка не проходит. Изменения
  игнорируемых файлов, временные правки и содержимое подмодулей
  могут остаться незамеченными.

## Установка

### 1. Плагин в Claude Code

Из локального пути:

```
/plugin marketplace add /home/sergey/brainstormer
/plugin install ai-brainstorm@brainstormer
```

Либо, если запушишь репозиторий на git-хостинг:

```
/plugin marketplace add <git-url-репозитория>
/plugin install ai-brainstorm@brainstormer
```

Обновление после изменений в репозитории:

```
/plugin marketplace update brainstormer
```

### 2. Плагин в Codex

Из локального пути:

```bash
codex plugin marketplace add /home/sergey/brainstormer
codex plugin add ai-brainstorm@brainstormer
```

Из GitHub:

```bash
codex plugin marketplace add GeTechG/ai-brainstormer
codex plugin add ai-brainstorm@brainstormer
```

Обновление Git-маркетплейса и переустановка новой версии:

```bash
codex plugin marketplace upgrade brainstormer
codex plugin add ai-brainstorm@brainstormer
```

После установки или обновления открой новую сессию Codex, чтобы она подхватила
скиллы плагина. Плагин также приносит `Stop`-хук стоп-гейта `ai-review`: Codex
запускает хуки плагинов только после одобрения в `/hooks`, а до включения гейта
в репозитории (`stop_gate.py --enable`) хук ничего не делает.

### 3. Скиллы в opencode

opencode автоматически находит скиллы в
`~/.config/opencode/skills/` (глобально) или `<проект>/.opencode/skills/`
(проектно), а JS-плагины — в соседней папке `plugins/`. Установщик в корне
репозитория раскладывает оба скилла и плагин стоп-гейта
`ai-review-stop-gate.js` (он ничего не делает, пока гейт не включён в репозитории):

```bash
./install-opencode.sh                     # глобально, симлинками (обновляются из git pull)
./install-opencode.sh --copy              # копией файлов вместо симлинков
./install-opencode.sh --project /путь/к/проекту   # только в один проект
```

Симлинки подхватывают изменения после `git pull`. Существующие папки
скиллов установщик не перезаписывает. Для обновления копий перенеси
прежние папки в резервное место и повтори установку с `--copy`.
В новой сессии opencode проверь, видит ли инструмент `skill` оба скилла
`ai-brainstorm` и `ai-review`.

### 4. Плагин в Antigravity

В `plugins/ai-brainstorm/` лежит нативный манифест `.antigravity-plugin/plugin.json`
и корневой `hooks.json` со `Stop`-хуком стоп-гейта `ai-review` (выключен по
умолчанию). Установка через `agy`:

Из локального пути:

```bash
agy plugin install /home/sergey/brainstormer/plugins/ai-brainstorm
```

Из GitHub:

```bash
agy plugin install https://github.com/GeTechG/ai-brainstormer/tree/master/plugins/ai-brainstorm
```

Либо для живой разработки (обновление через `git pull` без переустановки) —
симлинк в `~/.gemini/config/plugins/ai-brainstorm`:

```bash
mkdir -p ~/.gemini/config/plugins
ln -sfn /home/sergey/brainstormer/plugins/ai-brainstorm ~/.gemini/config/plugins/ai-brainstorm
```

Проверка: `agy plugin list` должен показать `ai-brainstorm`, а
`agy plugin validate ./plugins/ai-brainstorm` — 2 скилла и 1 хук. После
установки открой новую сессию Antigravity.

### 5. CLI-участники

Участники — это headless-вызовы CLI; нужны те, кого выберешь в штурм/ревью
(минимум два разных для кросс-модельности). Каждый должен быть установлен и
аутентифицирован:

```
claude --version     # Claude Code
codex --version      # Codex; вход: codex login
opencode --version   # opencode; вход: opencode auth login (или API-ключи провайдеров в env)
agy --version        # Antigravity; проверка входа и списка моделей: agy models
```

### Диагностика

Проверка из корня репозитория. Повтори `--cli` для нужных участников.
Без фильтра раннер проверяет все четыре CLI, поэтому отсутствие даже
необязательного участника даст общий `ok: false`.

```bash
python3 plugins/ai-brainstorm/skills/ai-brainstorm/scripts/run_round.py --check --cli codex --cli agy
python3 plugins/ai-brainstorm/skills/ai-review/scripts/stop_gate.py --status
```

По умолчанию проверка не вызывает модели. Для Claude используется
`claude auth status --json`. Явный `--probe-claude` отправит платный пробный
запрос. Статус входа не подтверждает наличие квоты и доступ к конкретной
модели. Имена моделей и уровни усилия берутся из настроек CLI, если ты
не указал их сам. Для opencode v2 при явном выборе усилия нужна и модель.

## Использование

### Штурм и совместное исследование (`ai-brainstorm`)

| Пример запроса | Как пройдёт работа |
|---|---|
| «Пусть Claude и Codex проверят план миграции кэша» | `adversarial_review`. Независимое изучение, критика плана и проверка ответов ведущего. |
| «Пусть две модели на равных сравнят направления развития проекта» | `symmetric_deliberation`. Участники проверяют спорные тезисы и фиксируют оставшиеся разногласия. |
| «Пусть Codex и agy совместно исследуют поддержку очередей на декабрь 2026 года, сверьте выводы с первоисточниками» | `joint_research`. Участники делят вопрос, обмениваются тезисами без имён авторов и сверяют их с источниками. |

По умолчанию участвуют Claude и Codex. Результат на языке пользователя
сохраняется в `brainstorms/<slug>/final-plan.md`. В режиме исследования
там будет отчёт со ссылками и ограничениями, а в `evidence.json` —
история проверки тезисов. Для локального исследования можно прямо
запретить внешние источники.

### Кросс-модельное ревью (`ai-review`)

Внеси изменения в проект (можно не коммитить) и попроси ревью, например:

> «пусть codex отревьюит мои изменения»
> «прогони кросс-модельное ревью незакоммиченных правок и крути, пока не будет чисто»
> «пусть другая модель отревьюит этот PR / ветку»

По умолчанию судья проверяет незакоммиченные изменения, включая содержимое
новых файлов. Можно указать пути, коммит или ветку относительно общей базы
(`git diff base...HEAD`). Для критичных контрактов есть режим двух независимых
ревьюеров, которые получают один и тот же зафиксированный diff. Для всего
проекта есть аудит по специализациям. Судьями могут быть Codex, Claude и agy.

В обычном режиме судья повторно проверяет исправления в той же сессии.
Замечание закрывается после проверки исправления или аргументированного
возражения. Ответ `INCOMPLETE` означает, что часть работы проверить не удалось.
При ошибке, неполном покрытии или открытых существенных замечаниях
`reviews/<slug>/` сохраняется для продолжения. После подтверждённого
`CLEAN` рабочая папка удаляется, если её не просили оставить.

Если другие провайдеры недоступны (не установлены, не залогинены или нет квоты),
ревью можно провести в чистой сессии **своего семейства моделей**, выбрав как
можно более умную модель (и высокий уровень рассуждений), с явным предупреждением
об ослабленном кросс-модельном разнообразии.

Судья возвращает JSON по `findings.schema.json`. Для каждого замечания
нужны место, условие воспроизведения, последствие и основание. Раннер
проверяет формат, идентификаторы и согласованность вердикта с замечаниями.
Приоритет можно задать в запросе, например «проверь в первую очередь
логику повторных попыток».

**Стоп-гейт (опционально; Claude Code, Codex, opencode, Antigravity).** «Включи
review gate» — и перед каждым завершением хода, в котором менялся код, судья
другой модели смотрит незакоммиченный дифф и может заблокировать остановку с
причиной (`BLOCK:`), пока замечание не исправлено или не оспорено. Судья
выбирается автоматически по хосту: из Claude Code — codex (затем agy), из
Codex — claude (затем agy), из opencode или Antigravity — codex (затем claude);
если другие провайдеры недоступны, `auto` откатывается на чистую сессию своего
семейства с наиболее сильной моделью/усилиями (`claude`: `opus` + `high`,
`codex`/`agy`: `high`). В Claude Code и Codex это `Stop`-хук
плагина из `hooks/hooks.json` (в Codex хук нужно один раз доверить в `/hooks`);
в Antigravity — корневой `hooks.json` плагина (`Stop`-хук с `decision: "continue"`);
в opencode — плагин `ai-review-stop-gate.js` (работает и с API плагинов v1, и с
v2), который ставит `install-opencode.sh` и который превращает `BLOCK` в
follow-up промпт. Включается на репозиторий
(`stop_gate.py --enable|--disable|--status`), настройка хранится в `.git/` и
действует и на все worktree этого репозитория. Ходы без изменений дерева
бесплатны; сбой гейта не блокирует сессию.

## Замечания

- Папки `brainstorms/` и `reviews/` создаются в том проекте, где идёт работа —
  это рантайм-вывод, в этот репозиторий они не входят (см. `.gitignore`).
  В другом проекте проверь его `.gitignore` перед коммитом. В логах могут
  быть фрагменты кода и ответов моделей.
- Если раньше скилл стоял как персональный (`~/.claude/skills/ai-brainstorm/`,
  `~/.gemini/config/skills/ai-brainstorm/` или `~/.config/opencode/skills/ai-brainstorm/`
  как копия), после установки плагина/скрипта персональную копию лучше удалить,
  чтобы скилл не задваивался. (Симлинк из `install-opencode.sh` дублирования не
  даёт — это и есть установка.)

## Требования и тесты

Нужны Python 3 со стандартной библиотекой, Git и выбранные CLI с активным
входом. Для кросс-модельного результата выбирай разные семейства моделей.

Локальные тесты работают без ключей и платных запросов.

```bash
python3 -m unittest discover -s plugins/ai-brainstorm/skills/ai-brainstorm/scripts
python3 -m unittest discover -s plugins/ai-brainstorm/skills/ai-review/scripts
```
