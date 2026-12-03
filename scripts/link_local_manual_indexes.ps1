[CmdletBinding()]
param(
    [string]$SourceDir = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$targetDir = Join-Path $repoRoot "data\manual_index"
$pythonExe = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $pythonExe)) {
    $pythonExe = "python"
}

if ([string]::IsNullOrWhiteSpace($SourceDir)) {
    $candidates = @(
        (Join-Path (Split-Path -Parent $repoRoot) "Masbar-RAG-Manual-Indexes\Masbar-RAG-Manual-Indexes\indexes"),
        (Join-Path (Split-Path -Parent $repoRoot) "Masbar-RAG-Manual-Indexes\indexes")
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Container) {
            $SourceDir = $candidate
            break
        }
    }
}

if ([string]::IsNullOrWhiteSpace($SourceDir) -or -not (Test-Path -LiteralPath $SourceDir -PathType Container)) {
    throw "Could not find manual index source directory. Pass -SourceDir <path-to-indexes>."
}

$files = Get-ChildItem -LiteralPath $SourceDir -Filter "*.json" -File
if (-not $files) {
    throw "No .json manual index files found in: $SourceDir"
}

New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
foreach ($file in $files) {
    Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $targetDir $file.Name) -Force
    Write-Host "Linked: $($file.Name) -> data\manual_index\$($file.Name)" -ForegroundColor Green
}

& $pythonExe -c "import sys; sys.path.insert(0, r'$repoRoot\backend'); from app.knowledge.manual_index import ManualLibrary; lib = ManualLibrary.load(r'$targetDir'); print(f'Loaded {len(lib.documents)} documents and {len(lib.chunks)} chunks.'); [print(f'  - {d.doc_id}: {d.title} ({d.page_count} pages)') for d in lib.list_documents()]"
