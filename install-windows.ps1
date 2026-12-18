# Ставит островок на Windows: зависимости, MusicIsland.exe (pythonw под своим именем — видно в диспетчере задач),
# ярлык автозапуска. Затем запускает островок. Запуск: правый клик по файлу → «Выполнить с помощью PowerShell».
$py = Split-Path (Get-Command pythonw).Source
& "$py\python.exe" -m pip install -q -r "$PSScriptRoot\requirements-windows.txt"
Copy-Item "$py\pythonw.exe" "$py\MusicIsland.exe" -Force
$lnk = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Startup'))\MusicIsland.lnk")
$lnk.TargetPath = "$py\MusicIsland.exe"
$lnk.Arguments = "`"$PSScriptRoot\island.pyw`""
$lnk.WorkingDirectory = $PSScriptRoot
$lnk.Save()
Start-Process "$py\MusicIsland.exe" -ArgumentList "`"$PSScriptRoot\island.pyw`"" -WorkingDirectory $PSScriptRoot
Write-Output "Готово: островок запущен и будет стартовать вместе с Windows."
