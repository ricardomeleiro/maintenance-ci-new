#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

MSG="${1:-feat: integracao Authentik OIDC, Hub Chouest, subpath /predial360, calendario e indicadores}"

# Protecao contra locks/refs do Google Drive
find .git -name "*.lock" -delete 2>/dev/null || true
git fetch origin main
find .git -name "*.lock" -delete 2>/dev/null || true
if ! git show-ref --verify --quiet refs/heads/main; then
  git update-ref refs/heads/main refs/remotes/origin/main
  git symbolic-ref HEAD refs/heads/main
  git reset --mixed HEAD
fi

echo "==> Verificando alteracoes..."
git add -A
git reset -q -- .env .env.portainer.local env.portainer.env 2>/dev/null || true
git status -s

if ! git diff --cached --quiet; then
  echo "==> Criando commit: $MSG"
  git commit -m "$MSG"
else
  echo "==> Nenhuma alteracao nova para commitar."
fi

SHORT_SHA="$(git rev-parse --short=7 HEAD)"

echo "==> Enviando para origin/main..."
git push origin main

echo ""
echo "Push concluido com sucesso!"
echo "Acompanhe o build no GitHub Actions:"
echo "  https://github.com/ricardomeleiro/maintenance-ci-new/actions"
echo ""
echo "Imagens que serao atualizadas no Docker Hub para o Portainer:"
echo "  rickdevs/manutencao-app:latest"
echo "  rickdevs/manutencao-app:sha-${SHORT_SHA}"
echo "  rickdevs/manutencao-nginx:latest"
