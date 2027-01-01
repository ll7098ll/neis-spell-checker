param(
    [string]$ReleaseName,
    [switch]$PublicBuild
)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { throw "uv sync --locked --group dev 명령으로 개발 환경을 준비하세요." }
if (-not $ReleaseName) {
    $version = & $python tools\windows_version.py
    if ($LASTEXITCODE -ne 0) { throw "프로젝트 버전을 확인하세요." }
    $ReleaseName = "학교생활기록부_점검기_v${version}_UI2"
}
if ($ReleaseName -notmatch '^[가-힣A-Za-z0-9._-]+\z' -or $ReleaseName -in @(".", "..")) {
    throw "배포 파일명을 확인하세요."
}

# Keep previous binaries and build directories intact.
$outDist = Join-Path $PSScriptRoot "dist_onefile"
$buildRoot = Join-Path $PSScriptRoot "build"
$distExe = Join-Path $outDist "$ReleaseName.exe"
if (Test-Path -LiteralPath $distExe) {
    throw "기존 배포본을 유지합니다. -ReleaseName 옵션으로 새 파일명을 지정하세요."
}
$optionalAssets = @()
if (Test-Path -LiteralPath "assets\FilePathCheckerModule.dll" -PathType Leaf) {
    if ($PublicBuild) { throw "공개 배포본에는 FilePathCheckerModule.dll을 포함할 수 없습니다." }
    $optionalAssets = @("--add-data", "assets\FilePathCheckerModule.dll;assets")
}
$versionFile = Join-Path $buildRoot "$ReleaseName.txt"
& $python tools\windows_version.py --output "$versionFile"
if ($LASTEXITCODE -ne 0) { throw "Windows 버전 정보 생성에 실패했습니다." }
& $python -m PyInstaller `
    --noconfirm `
    --workpath "$buildRoot" `
    --specpath "$PSScriptRoot" `
    --onefile `
    --windowed `
    --icon "assets\checker.ico" `
    --version-file "$versionFile" `
    --distpath "$outDist" `
    --name "$ReleaseName" `
    --paths "src" `
    --add-data "config\whitelist_default.txt;config" `
    --add-data "config\forbidden_words_default.txt;config" `
    @optionalAssets `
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
    --hidden-import "PySide6.QtPrintSupport" `
    --hidden-import "PySide6.QtPdf" `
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

$sizeMB = [math]::Round((Get-Item -LiteralPath $distExe).Length / 1MB, 1)
Write-Output "배포본 생성 완료 $distExe ($sizeMB MB)"
