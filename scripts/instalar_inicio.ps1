<#
.SYNOPSIS
    Instala (o desinstala) el panel de puertos para que arranque al iniciar sesión.

.DESCRIPTION
    Crea el entorno .venv.win si no existe, instala el paquete en modo editable con
    el extra [web] (psutil) y deja un acceso directo en la carpeta Inicio del usuario
    que lanza `pythonw.exe -m puertos.web` sin ventana de consola.

    Por qué un acceso directo en Inicio y no una tarea programada ni un servicio:
    explorer.exe debe abrirse en el escritorio del usuario, así que el proceso tiene
    que correr en su sesión interactiva. El acceso directo lo garantiza con una sola
    pieza, igual que ya hace Ollama en esta máquina.

.PARAMETER Desinstalar
    Borra el acceso directo de Inicio (no toca el entorno).

.PARAMETER Puerto
    Puerto del panel (80 por defecto, para que baste con escribir `localhost`).

.EXAMPLE
    .\scripts\instalar_inicio.ps1
    .\scripts\instalar_inicio.ps1 -Desinstalar
#>
[CmdletBinding()]
param(
    [switch] $Desinstalar,
    [ValidateRange(1, 65535)]
    [int] $Puerto = 80
)

$ErrorActionPreference = 'Stop'

function Invoke-Checked {
    # $ErrorActionPreference='Stop' no cubre el código de salida de un .exe:
    # sin esto, un fallo de uv seguiría adelante y crearía un acceso directo a
    # un pythonw.exe inexistente.
    param([string] $Descripcion, [scriptblock] $Comando)
    & $Comando
    if ($LASTEXITCODE -ne 0) {
        throw "$Descripcion falló con código $LASTEXITCODE"
    }
}

function Get-UvInvoker {
    # juanj usa `uv` como gestor; si no está en PATH se prueba como módulo del
    # Python del sistema (así está instalado en esta máquina).
    if (Get-Command uv -ErrorAction SilentlyContinue) { return @('uv') }
    & python -m uv --version *> $null
    if ($LASTEXITCODE -eq 0) { return @('python', '-m', 'uv') }
    throw 'No se encuentra uv (ni `uv` ni `python -m uv`). Instálalo: https://docs.astral.sh/uv/'
}

$repo = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $repo '.venv.win'
$pythonw = Join-Path $venv 'Scripts\pythonw.exe'
$startup = [Environment]::GetFolderPath('Startup')
$lnk = Join-Path $startup 'puertos-web.lnk'

if ($Desinstalar) {
    if (Test-Path $lnk) {
        Remove-Item $lnk
        Write-Host "Eliminado $lnk"
    } else {
        Write-Host 'No había acceso directo que eliminar.'
    }
    return
}

if (-not (Test-Path $pythonw)) {
    Write-Host "Creando entorno en $venv ..."
    $uv = Get-UvInvoker                      # p. ej. @('python', '-m', 'uv')
    $uvExe = $uv[0]
    $uvPrefix = @($uv | Select-Object -Skip 1)
    Push-Location $repo
    try {
        Invoke-Checked 'uv venv' { & $uvExe @uvPrefix venv .venv.win }
        Invoke-Checked 'uv pip install' {
            & $uvExe @uvPrefix pip install --python "$venv\Scripts\python.exe" -e '.[web]'
        }
    } finally {
        Pop-Location
    }
}
if (-not (Test-Path $pythonw)) {
    throw "No existe $pythonw tras crear el entorno; revisa la salida de uv."
}

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($lnk)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = "-m puertos.web --port $Puerto"
$shortcut.WorkingDirectory = $repo
$shortcut.Description = 'Panel de puertos ocupados en http://localhost/'
$shortcut.Save()

Write-Host "Acceso directo creado: $lnk"
Write-Host "Se lanzará al iniciar sesión. Para arrancarlo ahora sin esperar:"
Write-Host "    Start-Process '$pythonw' -ArgumentList '-m puertos.web --port $Puerto' -WorkingDirectory '$repo'"
