# setup-toolchain.ps1
#
# Instala o toolchain completo do Horizons Mod Bridge.
# Feito para ser reexecutado com segurança: cada passo checa se ja existe.
#
#   powershell -ExecutionPolicy Bypass -File tools\setup-toolchain.ps1
#
# Depois de rodar, ABRA UM NOVO TERMINAL para o PATH atualizar.

$ErrorActionPreference = 'Continue'
$fail = 0

function Step($nome, $cmd) {
    Write-Host "`n=== $nome ===" -ForegroundColor Cyan
    & cmd
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  [FALHOU] $nome (exit $LASTEXITCODE)" -ForegroundColor Red
        $script:fail++
    } else {
        Write-Host "  [OK] $nome" -ForegroundColor Green
    }
}

function Presente($exe) { return [bool](Get-Command $exe -ErrorAction SilentlyContinue) }

# ---------------------------------------------------------------- Rust
if (Presente 'cargo') {
    Write-Host "[skip] Rust ja instalado: $(cargo --version)"
} else {
    Step "Rust (rustup, toolchain MSVC)" {
        winget install --id Rustlang.Rustup -e --silent --accept-package-agreements --accept-source-agreements
    }
    # rustup instalado por winget pode precisar de init do toolchain default
    $cargo = "$env:USERPROFILE\.cargo\bin\cargo.exe"
    if (-not (Test-Path $cargo)) {
        Write-Host "  executando rustup default stable-msvc ..."
        & "$env:USERPROFILE\.cargo\bin\rustup.exe" default stable-msvc
    }
}

# ---------------------------------------------------------------- MSVC linker
# Rust no Windows precisa do linker da Microsoft para linkar binarios.
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$hasMsvc = $false
if (Test-Path $vswhere) {
    $p = & $vswhere -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    $hasMsvc = [bool]$p
}
if ($hasMsvc) {
    Write-Host "[skip] MSVC Build Tools ja instalados"
} else {
    Step "Visual Studio 2022 Build Tools (workload C++)" {
        winget install --id Microsoft.VisualStudio.2022.BuildTools -e --silent `
            --accept-package-agreements --accept-source-agreements `
            --override "--quiet --wait --norestart --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
    }
}

# ---------------------------------------------------------------- JDK
if (Presente 'javac') {
    Write-Host "[skip] JDK ja instalado: $(javac -version 2>&1)"
} else {
    Step "Temurin JDK 21" {
        winget install --id EclipseAdoptium.Temurin.21.JDK -e --silent --accept-package-agreements --accept-source-agreements
    }
}

# ---------------------------------------------------------------- Node
if (Presente 'node') {
    Write-Host "[skip] Node ja instalado: $(node --version)"
} else {
    Step "Node.js LTS" {
        winget install --id OpenJS.NodeJS.LTS -e --silent --accept-package-agreements --accept-source-agreements
    }
}

# ---------------------------------------------------------------- Git
if (Presente 'git') {
    Write-Host "[skip] Git ja instalado: $(git --version)"
} else {
    Step "Git" {
        winget install --id Git.Git -e --silent --accept-package-agreements --accept-source-agreements
    }
}

# ---------------------------------------------------------------- flatc
$flatcDir = "$env:USERPROFILE\.local\bin"
$flatcExe = Join-Path $flatcDir "flatc.exe"
if (Test-Path $flatcExe) {
    Write-Host "[skip] flatc ja instalado: $(& $flatcExe --version)"
} else {
    Step "flatc (FlatBuffers)" {
        New-Item -ItemType Directory -Force -Path $flatcDir | Out-Null
        $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/google/flatbuffers/releases/latest" `
            -Headers @{ "User-Agent" = "horizons" }
        $asset = $rel.assets | Where-Object { $_.name -eq "Windows.flatc.binary.zip" } | Select-Object -First 1
        if (-not $asset) { throw "asset flatc Windows nao encontrado" }
        $zip = Join-Path $env:TEMP "flatc.zip"
        Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $zip -UseBasicParsing
        Expand-Archive -Path $zip -DestinationPath $flatcDir -Force
    }
}
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath -notlike "*$flatcDir*") {
    [Environment]::SetEnvironmentVariable("Path", "$userPath;$flatcDir", "User")
    Write-Host "[PATH] $flatcDir adicionado permanentemente"
}

# ---------------------------------------------------------------- cargo-tauri
if (Presente 'cargo') {
    Step "tauri-cli" {
        cargo install tauri-cli --version "^2" --locked
    }
}

# ---------------------------------------------------------------- resumo
Write-Host "`n==============================" -ForegroundColor Cyan
Write-Host " RESUMO" -ForegroundColor Cyan
Write-Host "==============================" -ForegroundColor Cyan
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User")
foreach ($t in @('cargo','rustc','java','javac','node','npm','git','flatc')) {
    $c = Get-Command $t -ErrorAction SilentlyContinue
    if ($c) { Write-Host ("  {0,-7} OK" -f $t) -ForegroundColor Green }
    else    { Write-Host ("  {0,-7} AUSENTE" -f $t) -ForegroundColor Yellow }
}
if ($fail -gt 0) {
    Write-Host "`n$fail passo(s) falharam. Reexecute o script; os que ja passaram serao pulados." -ForegroundColor Red
} else {
    Write-Host "`nToolchain completo. ABRA UM NOVO TERMINAL." -ForegroundColor Green
}
exit $fail
