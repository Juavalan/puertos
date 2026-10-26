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
    [int] $Puerto = 80
)

$ErrorActionPreference = 'Stop'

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
    Push-Location $repo
    try {
        python -m uv venv .venv.win
        python -m uv pip install --python $venv\Scripts\python.exe -e '.[web]'
    } finally {
        Pop-Location
    }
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
