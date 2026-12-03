$ErrorActionPreference = 'Stop'
$env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
if ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value -cne '__SID__') { exit 2 }
$path = [IO.Path]::Combine([Environment]::GetFolderPath('LocalApplicationData'), 'SafeCode-policy-__ID__.bin')
$key = $null
try {
    # Open the caller's pinned, delete-on-close file with compatible sharing.
    $stream = [IO.File]::Open($path, 'Open', 'Read', [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete)
    try {
        if ($stream.Length -gt 1048576) { throw 'size' }
        $buffer = New-Object IO.MemoryStream
        $stream.CopyTo($buffer)
        $bytes = $buffer.ToArray()
    } finally { $stream.Dispose() }
    $digest = [Security.Cryptography.SHA256]::Create().ComputeHash($bytes)
    if ([BitConverter]::ToString($digest).Replace('-', '') -cne '__DIGEST__') { throw 'digest' }
    Add-Type -AssemblyName System.Security
    $plain = [Security.Cryptography.ProtectedData]::Unprotect($bytes, $null, 'CurrentUser')
    try { $request = [Text.Encoding]::UTF8.GetString($plain) | ConvertFrom-Json }
    finally { [Array]::Clear($plain, 0, $plain.Length) }

    $allowed = @('deploymentMode','disableDeploymentModeChooser','deploymentDisplayName','inferenceProvider',
        'inferenceGatewayBaseUrl','inferenceGatewayApiKey','inferenceGatewayAuthScheme','inferenceCredentialKind',
        'inferenceModels','modelDiscoveryEnabled','autoModeEnabled','inferenceGatewayAutoModeServerChecks',
        'codeDefaultPermissionMode','chatTabEnabled','deploymentOrganizationUuid','claudeAiImport',
        'autoModeClassifierModel','defaultModelEffort','alwaysStartWithDefaultModel','inferenceModelPricingEnabled','endUserAttribution')
    $entries = @($request.Changes.PSObject.Properties)
    foreach ($entry in $entries) {
        if ($entry.Name -cnotin $allowed) { throw 'field' }
    }
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('SOFTWARE\Policies\Claude')
    function Matches($name, $value) {
        $current = $key.GetValue($name, $null, 'DoNotExpandEnvironmentNames')
        if ($null -eq $value) { return ($null -eq $current) }
        if ($null -eq $current) { return $false }
        if ($value.Kind -eq 1) { return ($key.GetValueKind($name) -eq 'DWord' -and $current -eq $value.Number) }
        return ($key.GetValueKind($name) -eq 'String' -and $current -ceq $value.Text)
    }
    function WriteValue($name, $value) {
        if ($null -eq $value) { $key.DeleteValue($name, $false) }
        elseif ($value.Kind -eq 1) { $key.SetValue($name, [int]$value.Number, 'DWord') }
        else { $key.SetValue($name, [string]$value.Text, 'String') }
    }
    $applied = New-Object Collections.Stack
    try {
        foreach ($entry in $entries) {
            if (!(Matches $entry.Name $entry.Value.Before)) {
                if ($request.Undo) { continue }
                throw 'conflict'
            }
            WriteValue $entry.Name $entry.Value.After
            $applied.Push($entry)
        }
    } catch {
        foreach ($entry in $applied) {
            if (Matches $entry.Name $entry.Value.After) { WriteValue $entry.Name $entry.Value.Before }
        }
        throw
    }
} catch {
    if ($_.Exception.Message -eq 'conflict') { exit 3 }
    exit 1
} finally { if ($key) { $key.Dispose() } }
exit 0
