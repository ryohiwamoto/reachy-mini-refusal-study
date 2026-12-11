[CmdletBinding()]
param(
    [string] $InitialDirectory
)

$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$exitCode = 2
try {
    $dialog.Description = 'Select the folder containing survey videos.'
    $dialog.ShowNewFolderButton = $false
    if (-not [string]::IsNullOrWhiteSpace($InitialDirectory)) {
        $initialPath = [System.IO.Path]::GetFullPath($InitialDirectory)
        if ([System.IO.Directory]::Exists($initialPath)) {
            $dialog.SelectedPath = $initialPath
        }
    }

    if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::Out.WriteLine([System.IO.Path]::GetFullPath($dialog.SelectedPath))
        $exitCode = 0
    }
}
finally {
    $dialog.Dispose()
}
exit $exitCode
