# Set the default Windows audio endpoint (capture or render).
# Usage:  powershell -ExecutionPolicy Bypass -File set-audio-default.ps1 -Kind Capture -Match "Stereo input"
# The -Match value is a plain substring of the friendly name; keep it ASCII-safe.
param(
    [ValidateSet('Capture', 'Render')]
    [string]$Kind = 'Capture',
    [string]$Match = 'Stereo input'
)

$ErrorActionPreference = 'Stop'

$interop = @'
using System;
using System.Runtime.InteropServices;

[ComImport, Guid("870af99c-171d-4f9e-af0d-e63df40c2bc9")]
public class CPolicyConfigClient { }

[ComImport, Guid("f8679f50-850a-41cf-9c72-430f290290c8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IPolicyConfig
{
    int GetMixFormat(string deviceId, out IntPtr format);
    int GetDeviceFormat(string deviceId, bool defaultFormat, out IntPtr format);
    int ResetDeviceFormat(string deviceId);
    int SetDeviceFormat(string deviceId, IntPtr endpointFormat, IntPtr mixFormat);
    int GetProcessingPeriod(string deviceId, bool defaultPeriod, out long min, out long max);
    int SetProcessingPeriod(string deviceId, IntPtr period);
    int GetShareMode(string deviceId, out IntPtr mode);
    int SetShareMode(string deviceId, IntPtr mode);
    int GetPropertyValue(string deviceId, IntPtr key, out IntPtr value);
    int SetPropertyValue(string deviceId, IntPtr key, IntPtr value);
    int SetDefaultEndpoint(string deviceId, int role);
    int SetEndpointVisibility(string deviceId, int visible);
}

public static class AudioDefault
{
    public static string SetDefault(string endpointId)
    {
        var policy = (IPolicyConfig)new CPolicyConfigClient();
        var results = new int[3];
        for (int role = 0; role < 3; role++)
        {
            results[role] = policy.SetDefaultEndpoint(endpointId, role);
        }
        return string.Join(",", results);
    }
}
'@

Add-Type -TypeDefinition $interop

$root = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\$Kind"
$nameKey = '{a45c254e-df1c-4efd-8020-67d146a850e0},2'
$hit = $null

foreach ($device in Get-ChildItem $root) {
    $props = Join-Path $device.PSPath 'Properties'
    if (-not (Test-Path $props)) { continue }
    $name = (Get-ItemProperty -Path $props -ErrorAction SilentlyContinue).$nameKey
    if ($null -eq $name) { continue }
    $state = (Get-ItemProperty -Path $device.PSPath -ErrorAction SilentlyContinue).DeviceState
    $mark = if ($name -like "*$Match*") { '  <== match' } else { '' }
    Write-Host ("{0,-46} state={1}{2}" -f $name, $state, $mark)
    if (-not $hit -and $name -like "*$Match*") {
        $hit = $device.PSChildName
    }
}

if (-not $hit) {
    Write-Host "no endpoint matched '$Match'"
    exit 1
}

$endpointId = "{0.0.0.00000000}." + $hit
Write-Host "switching default $Kind to $endpointId"
$result = [AudioDefault]::SetDefault($endpointId)
Write-Host "SetDefaultEndpoint results (console, communications, default): $result"
