$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot
$env:GH_CONFIG_DIR = "C:\Users\jesus\.gh-nuvio"

Write-Host "Generando catálogos de Ñuvio..." -ForegroundColor Cyan
python build_catalogs.py
if ($LASTEXITCODE -ne 0) {
    Write-Error "Error al ejecutar build_catalogs.py (código $LASTEXITCODE)."
    exit $LASTEXITCODE
}

git add .
if ($LASTEXITCODE -ne 0) {
    Write-Error "Error al ejecutar git add."
    exit $LASTEXITCODE
}

$changes = git status --porcelain
if (-not $changes) {
    Write-Host "No hay cambios nuevos para publicar." -ForegroundColor Yellow
    exit 0
}

git commit -m "Actualizar catálogos"
if ($LASTEXITCODE -ne 0) {
    Write-Error "Error al ejecutar git commit."
    exit $LASTEXITCODE
}

git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push
if ($LASTEXITCODE -ne 0) {
    Write-Error "Error al ejecutar git push."
    exit $LASTEXITCODE
}

Write-Host "Catálogos de Ñuvio publicados en GitHub Pages correctamente." -ForegroundColor Green
