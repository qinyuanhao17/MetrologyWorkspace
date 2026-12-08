# Windows x64 本地打包

## 1. 准备构建环境

在 Windows x64 上打开 PowerShell，进入含有 `MetrologyWorkspace.spec` 的项目根目录。使用现有的 `.venv`。如果还没有虚拟环境，可用已安装的 64 位 Python 3.12 执行 `py -3.12 -m venv .venv` 创建。以下命令在同一个 PowerShell 窗口中执行。

```powershell
$python = (Resolve-Path -LiteralPath '.\.venv\Scripts\python.exe').Path
& $python -m pip install -r requirements.txt -r requirements-build.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
```

## 2. 构建 PyInstaller 便携版

用项目现有的 [PyInstaller 配置](../MetrologyWorkspace.spec) 构建。每次构建使用 `dist` 下带时间戳的目录，方便保留旧包。 [PyInstaller spec 构建参数](https://pyinstaller.org/en/v6.17.0/spec-files.html)

```powershell
$tag = (Get-Content -LiteralPath .\VERSION -Raw).Trim()
$releaseVersion = $tag -replace '^v', ''
$buildRoot = Join-Path (Get-Location).Path ('dist\portable-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
$workDir = Join-Path $buildRoot 'work'

& $python -m PyInstaller --noconfirm --clean --distpath $buildRoot --workpath $workDir .\MetrologyWorkspace.spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }

$payload = Join-Path $buildRoot 'MetrologyWorkspace'
```

产物目录 `$payload` 内有 `MetrologyWorkspace.exe` 和 `_internal` 运行库目录，分发时两者需要放在一起。PyInstaller 配置会把 Help 和 `VERSION` 放入运行库目录。ZIP 文件名使用当前 `VERSION`，保留 ZX 标识。

## 3. 压缩并验证

在首次启动 EXE 前压缩整个产物目录，避免把运行后生成的本地设置打进包里。下面的命令也会把本次构建的 `VERSION` 文件放入包中，方便解压后确认版本。

```powershell
Copy-Item -LiteralPath .\VERSION -Destination (Join-Path $payload 'VERSION') -ErrorAction Stop
$zip = Join-Path $buildRoot "MetrologyWorkspace-Windows-x64-v$releaseVersion.zip"
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory(
    $payload, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $true
)
Get-FileHash -LiteralPath $zip -Algorithm SHA256

$smokeDir = Join-Path $buildRoot 'smoke'
Expand-Archive -LiteralPath $zip -DestinationPath $smokeDir -ErrorAction Stop
& (Join-Path $smokeDir 'MetrologyWorkspace\MetrologyWorkspace.exe')
```

确认解压出来的 EXE 能打开主窗口，再打开 **Help** 和一个常用工具检查界面。交付时使用 `$zip`；接收方完整解压后双击 `MetrologyWorkspace.exe` 即可，无需另装 Python。

## 4. 可选的 Inno Setup 安装包

如果还需要 `Setup.exe`，用 Inno Setup 的 `ISCC.exe` 编译安装脚本，并复用刚构建且已经验证过的 `$payload`。`ReleaseVersion` 用于显示和文件名，脚本会在文件名中补 `v`。`ReleaseFileVersion` 写入 Windows 文件版本，使用点分数字，例如 `5.7.0.1207`。 [安装脚本](../packaging/windows-installer.iss) · [Inno Setup 文件版本格式](https://jrsoftware.org/inno-setup/documentation/topic_setup_versioninfoversion.htm)

按本机安装位置调整 `$iscc`，并按本次版本更新 `$fileVersion`。 [Inno Setup 命令行定义参数](https://jrsoftware.org/inno-setup/documentation/topic_isppcc.htm)

```powershell
$iscc = 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
$fileVersion = '5.7.0.1207'
& $iscc ".\packaging\windows-installer.iss" "/DPayloadDir=$payload" "/DReleaseOutputDir=$buildRoot" "/DReleaseVersion=$releaseVersion" "/DReleaseFileVersion=$fileVersion"
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup build failed.' }
```

安装包会输出到 `$buildRoot`。如使用 NSIS，`packaging/build_installer.py` 接受数字版本或 ZX 版本。`--version` 必须与 ZIP 根目录下 `MetrologyWorkspace/VERSION` 的文字完全一致，并传入该 ZIP 的 `--portable-sha256`。ZIP 含 `.ref` 或其他工作区数据时会被拒绝。
