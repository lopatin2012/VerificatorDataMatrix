# deploy

Серверный запуск DataMatrix Verifier в Docker за существующим Caddy.

Compose создаёт контейнер `dm-verification` из образа
`datamatrix-verification:latest` и публикует порт `8501:8501` на хосте
(сеть `bridge`) — так же, как существующий серверный контейнер. Caddy
проксирует на хост-порт `8501`.

## Запуск

```bash
cd /opt/datamatrix/deploy
docker compose up -d --build
```

Если контейнер `dm-verification` уже был создан вручную или в Portainer
(без монтирования исходников), один раз удалите его и поднимите из этого
compose-файла:

```bash
docker rm -f dm-verification
docker compose up -d --build
```

## Обновление кода

Код репозитория монтируется в контейнер (`..:/app:ro`), поэтому после
`git pull` достаточно перезапустить контейнер — изменения подхватятся без
пересборки:

```bash
git pull
docker compose restart
```

Если контейнер перезапускается в Portainer, перезапуск (`Restart`) делает то
же самое, потому что том `..:/app:ro` уже прописан в контейнере.

### Если после `restart` версия осталась старой

`docker compose restart` **не перечитывает** `docker-compose.yml` и не
добавляет новые тома в уже существующий контейнер. Контейнер, созданный до
появления монтирования `..:/app:ro`, продолжает работать с кодом из образа,
поэтому и нужно пересоздание.

Один раз пересоздайте контейнер из актуального compose-файла:

```bash
cd /opt/datamatrix/deploy
git pull
docker rm -f dm-verification
docker compose up -d --build
```

Проверить, что в контейнере действительно смонтирован репозиторий (версия
должна совпадать с `version.py` в репозитории):

```bash
docker exec dm-verification cat /app/version.py
docker inspect -f '{{range .Mounts}}{{.Type}} {{.Source}} -> {{.Destination}}{{"\n"}}{{end}}' \
  dm-verification
```

Если в выводе `docker inspect` есть `bind ... -> /app`, то последующие
обновления применяются обычной парой `git pull` + `docker compose restart`.
Если монтирования нет — контейнер всё ещё старый (или стек в Portainer не
обновлён); нужно пересоздать его из этого `docker-compose.yml`.

Пересборка (`--build`) нужна только если изменились `requirements.txt` или
`Dockerfile`:

```bash
git pull
docker compose up -d --build --force-recreate
```

## Проверка

```bash
curl -fsS https://<домен>/api/version
curl -fsS -o /dev/null -w '%{http_code}\n' https://<домен>/
docker compose ps
docker compose logs --tail=100
```

Если контейнер не стартует, `docker compose logs datamatrix` покажет причину.
