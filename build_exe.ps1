$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Output "=== Building SINGLE-FILE portable Windows app: 학교생활기록부_오탈자_점검기.exe ==="

# Build into dist_onefile to avoid conflict if a previous build is currently open
$outDist = Join-Path $PSScriptRoot "dist_onefile"
if (Test-Path $outDist) { Remove-Item $outDist -Recurse -Force -ErrorAction SilentlyContinue }
if (Test-Path "build") { Remove-Item "build" -Recurse -Force -ErrorAction SilentlyContinue }

uv run pyinstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --distpath "$outDist" `
    --name "학교생활기록부_오탈자_점검기" `
    --paths "src" `
    --add-data "config;config" `
    --add-data "assets;assets" `
    --hidden-import "win32com" `
    --hidden-import "win32com.client" `
    --hidden-import "win32gui" `
    --hidden-import "win32con" `
    --hidden-import "pythoncom" `
    --hidden-import "pywintypes" `
    --collect-all "uiautomation" `
    --collect-all "kiwipiepy" `
    --collect-all "kiwipiepy_model" `
    --hidden-import "comtypes" `
    --hidden-import "comtypes.stream" `
    --hidden-import "lxml.etree" `
    --hidden-import "lxml._elementpath" `
    --hidden-import "openpyxl" `
    --exclude-module "PySide6.QtWebEngineCore" `
    --exclude-module "PySide6.QtWebEngineWidgets" `
    --exclude-module "PySide6.QtWebEngineQuick" `
    --exclude-module "PySide6.QtWebChannel" `
    --exclude-module "PySide6.QtPdf" `
    --exclude-module "PySide6.QtPdfWidgets" `
    --exclude-module "PySide6.QtQml" `
    --exclude-module "PySide6.QtQuick" `
    --exclude-module "PySide6.QtQuickWidgets" `
    --exclude-module "PySide6.QtQuick3D" `
    --exclude-module "PySide6.Qt3DCore" `
    --exclude-module "PySide6.Qt3DRender" `
    --exclude-module "PySide6.QtMultimedia" `
    --exclude-module "PySide6.QtMultimediaWidgets" `
    --exclude-module "PySide6.QtDesigner" `
    --exclude-module "PySide6.QtSql" `
    --exclude-module "PySide6.QtCharts" `
    --exclude-module "PySide6.QtGraphs" `
    --exclude-module "PySide6.QtPositioning" `
    --exclude-module "PySide6.QtSensors" `
    --exclude-module "PySide6.QtBluetooth" `
    --exclude-module "PySide6.QtNfc" `
    --exclude-module "PySide6.QtSpatialAudio" `
    --exclude-module "pytest" `
    app_entry.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller --onefile build failed with exit code $LASTEXITCODE"
}

$distExe = Join-Path $outDist "학교생활기록부_오탈자_점검기.exe"
$rootExe = Join-Path $PSScriptRoot "학교생활기록부_오탈자_점검기.exe"
Copy-Item $distExe $rootExe -Force

# Clean old onedir dist folder & shortcut if not currently in use
$oldDist = Join-Path $PSScriptRoot "dist"
if (Test-Path $oldDist) { Remove-Item $oldDist -Recurse -Force -ErrorAction SilentlyContinue }
$oldLnk = Join-Path $PSScriptRoot "학교생활기록부 오탈자 점검기.lnk"
if (Test-Path $oldLnk) { Remove-Item $oldLnk -Force -ErrorAction SilentlyContinue }

$sizeMB = [math]::Round((Get-Item $rootExe).Length / 1MB, 1)
Write-Output "=== Single-file build complete: $rootExe (${sizeMB} MB) ==="
