$ErrorActionPreference = 'Stop'
# Migration utility for older installations; never stops or launches the bot.
foreach ($botTaskName in @('Dem-tool', 'DEM-SeaTalk-Bot-AlwaysOn')) {
    $botTask = Get-ScheduledTask -TaskName $botTaskName -ErrorAction SilentlyContinue
    if ($botTask) { Unregister-ScheduledTask -TaskName $botTaskName -Confirm:$false }
}
Write-Output 'Auto-start removed. The running bot is unchanged. Use MO_BOT.bat to open manually.'
