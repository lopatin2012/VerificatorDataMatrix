# deploy

Серверный запуск DataMatrix Verifier в Docker за существующим Caddy.

Compose создаёт контейнер `datamatrix-datamatrix-1` из образа
`datamatrix-verifier:latest` и подключает его к внешней сети Caddy
(`deploy_default`, переопределяется `WEB_NETWORK`). Caddy проксирует на
`datamatrix:8501`; наружу порт не публикуется.

## Автоматический деплой (CI/CD)

После успешного CI на ветке `master` GitHub Actions автоматически запускает
workflow `Deploy` (`.github/workflows/deploy.yml`). Он заходит по SSH на сервер
(`PUBLIC_HOST`) и в `/opt/datamatrix`:

1. проверяет, что рабочее дерево чистое;
2. забирает `origin/master` (`git fetch` + `git merge --ff-only`);
3. пересоздаёт контейнер (`docker compose up -d --force-recreate`), а если
   изменились `requirements*.txt`, `Dockerfile` или `.dockerignore` —
   пересобирает образ (`--build`);
4. ждёт статус `healthy` и сверяет `https://etiketron.ru/api/version` с
   `version.py`;
5. при ошибке откатывает коммит и контейнер на предыдущее состояние.

Ручной запуск/повтор: GitHub → Actions → `Deploy` → `Run workflow`.
Нужные секреты репозитория: `DEPLOY_SSH_KEY_B64` (приватный SSH-ключ в base64),
`PUBLIC_HOST` (адрес сервера), опционально `DEPLOY_USER` (по умолчанию `root`).
Секреты хранятся в GitHub Secrets и не видны в публичном репозитории; deploy-
workflow запускается только для push в `master` этого репозитория (не для
PR/форков) или вручную через `workflow_dispatch`.

## Ручной запуск и проверка

```bash
cd /opt/datamatrix/deploy
docker compose up -d --build
```

Код репозитория монтируется в контейнер (`..:/app:ro`), поэтому после
`git pull` достаточно пересоздать контейнер:

```bash
git pull
cd deploy
docker compose up -d --force-recreate
```

`docker compose restart` не перечитывает `docker-compose.yml`; для применения
изменений compose-файла используйте `up -d --force-recreate`.

Проверить версию и монтирование:

```bash
docker exec datamatrix-datamatrix-1 cat /app/version.py
docker inspect -f '{{range .Mounts}}{{.Type}} {{.Source}} -> {{.Destination}}{{"\n"}}{{end}}' \
  datamatrix-datamatrix-1
curl -fsS https://etiketron.ru/api/version
curl -fsS -o /dev/null -w '%{http_code}\n' https://etiketron.ru/
docker compose ps
docker compose logs --tail=100
```

Пересборка (`--build`) нужна только если изменились `requirements.txt`,
`requirements-ml.txt`, `Dockerfile` или `.dockerignore`.
