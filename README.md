# brainstormer

Репозиторий-маркетплейс с плагином **`ai-brainstorm`** для Claude Code, Codex,
opencode и Antigravity — многоагентный кросс-модельный инструментарий. В плагине
**два скилла**:

- **`ai-brainstorm`** — мозговой штурм. Один **ведущий** (lead) пишет ответ, один
  или несколько **судей** (judges) состязательно его ревьюят раунд за раундом,
  пока не кончатся аргументы. На выходе — единый, закалённый критикой план.
- **`ai-review`** — кросс-модельное ревью кода. **Судья** другой модели (Claude →
  Codex по умолчанию, Codex → Claude, opencode / Antigravity → Codex/Claude) в
  чистой сессии ревьюит твои незакоммиченные изменения, а ты — **ответчик**,
  запустивший скилл, — чинишь или аргументированно оспариваешь каждое замечание
  раунд за раундом, пока судья не скажет «чисто».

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
│                   ├── lite-mode.md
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
- **Разница ролей.** В `ai-brainstorm` живая сессия — нейтральный оркестратор, а
  lead и судьи headless и read-only. В `ai-review` наоборот: живая сессия — это
  **ответчик**, который сам правит код и крутит цикл, а headless **судья** другой
  модели остаётся read-only и каждый раунд перечитывает живое дерево.
- **Read-only участников обеспечивает раннер** по-разному per CLI: у `codex` —
  наследование глобальных разрешений (или принудительная песочница `read-only`
  для судей `ai-review`), у `claude` — отключённые инструменты редактирования,
  у `opencode` — встроенный read-only агент `plan`, у `agy` — сессионные
  `--settings` с запретом `write_file(*)`; сверху — git-guard после каждого
  раунда.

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

У opencode нет манифестов плагинов — он сам находит скиллы в
`~/.config/opencode/skills/` (глобально) или `<проект>/.opencode/skills/`
(проектно), а JS-плагины — в соседней папке `plugins/`. Установщик в корне
репозитория раскладывает оба скилла и плагин стоп-гейта
`ai-review-stop-gate.js` (он ничего не делает, пока гейт не включён в репозитории):

```bash
./install-opencode.sh                     # глобально, симлинками (обновляются из git pull)
./install-opencode.sh --copy              # копией файлов вместо симлинков
./install-opencode.sh --project /путь/к/проекту   # только в один проект
```

Повторный запуск обновляет установку после `git pull`. Реальную (не-симлинк)
папку с тем же именем установщик не трогает. После установки открой новую
сессию opencode и проверь: `opencode debug skill` должен показать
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

Скилл сам делает preflight-проверку всех четырёх CLI перед запуском штурма
(`python3 .../scripts/run_round.py --check`).

## Использование

В любом проекте внутри Claude Code, Codex, opencode или Antigravity попроси
штурм, например:

> «проведи мозговой штурм: <тема>»
> «пусть claude и codex независимо обдумают X, а потом сведут к общему плану»

Оркестратор спросит тему и роли (по умолчанию `claude` — ведущий,
`codex` — судья), прогонит раунды и положит результат в
`brainstorms/<slug>/final-plan.md` внутри текущего проекта.

### Кросс-модельное ревью (`ai-review`)

Внеси изменения в проект (можно не коммитить) и попроси ревью, например:

> «пусть codex отревьюит мои изменения»
> «прогони кросс-модельное ревью незакоммиченных правок и крути, пока не будет чисто»
> «пусть другая модель отревьюит этот PR / ветку»

Область ревью — на выбор: незакоммиченные изменения (по умолчанию) или **целый
PR/ветка** (всё, что ветка привносит относительно базы, через merge-base-дифф
`git diff base...HEAD`; для GitHub-PR — сначала `gh pr checkout`). Скилл сделает
preflight судьи, запустит судью другой модели в чистой сессии и будет крутить
цикл: судья находит замечания → ты чинишь (в ветке — фикс-коммитами) или
оспариваешь → судья перепроверяет в той же сессии — пока не останется
блокеров/важных замечаний. Результат — `reviews/<slug>/review-summary.md`.
Если другие провайдеры недоступны (не установлены, не залогинены или нет квоты),
ревью можно провести в чистой сессии **своего семейства моделей**, выбрав как
можно более умную модель (и высокий уровень рассуждений), с явным предупреждением
об ослабленном кросс-модельном разнообразии.

Судья работает жёстко read-only: codex принудительно запускается в песочнице
`read-only` независимо от `sandbox_mode` в `~/.codex/config.toml`. Ответ судьи —
JSON по `findings.schema.json`, который форсит сам CLI (`--output-schema` /
`--json-schema`), с `confidence` у каждого замечания. Промпт — adversarial:
судья пытается сломать уверенность в изменении (границы доверия, потеря данных,
ретраи/идемпотентность, гонки, откат, совместимость). Можно задать фокус:
«ревью, фокус на логике ретраев».

**Облегчённый режим (перед коммитом).** Если нужна быстрая проверка перед
коммитом — попроси «облегчённое ревью» / «быстро погоняй судью перед коммитом».
В этом режиме не создаётся папка `reviews/<slug>/`: судья запускается сразу,
возвращает короткий список замечаний (без JSON-леджера), ты их правишь, и цикл
крутится максимум пару раундов до «чисто». Область — только незакоммиченные
правки, судья дешёвой/быстрой моделью — так дёшево по токенам. Итог выводится
прямо в чат, файла-результата нет. Для PR/ветки или серьёзного аудита — обычный
(полный) режим выше.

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
- Если раньше скилл стоял как персональный (`~/.claude/skills/ai-brainstorm/`,
  `~/.gemini/config/skills/ai-brainstorm/` или `~/.config/opencode/skills/ai-brainstorm/`
  как копия), после установки плагина/скрипта персональную копию лучше удалить,
  чтобы скилл не задваивался. (Симлинк из `install-opencode.sh` дублирования не
  даёт — это и есть установка.)

## Требования

- Claude Code CLI (`claude`), залогинен
- Codex CLI (`codex`), залогинен
- opencode CLI (`opencode`), залогинен (опционально — только если участвует в штурме)
- Antigravity CLI (`agy`), залогинен (опционально — только если участвует в штурме/ревью)
- Python 3 (только стандартная библиотека — внешних зависимостей нет)
