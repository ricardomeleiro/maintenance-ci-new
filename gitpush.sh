#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

MSG="${1:-feat: calendario de manutencoes, fornecedor no N2 e indicadores de duracao e custo}"

echo "==> Verificando alteracoes..."
git status -s

git add -A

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
