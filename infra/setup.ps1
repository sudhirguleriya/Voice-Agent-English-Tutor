<#
.SYNOPSIS
  One-time (and re-runnable) setup of Voice Coach on Azure: free F1 web app, owner-only Microsoft sign-in,
  secret-less GitHub deploy, $1 budget alert.

.DESCRIPTION
  Run from the repo root, signed in with `az login` (as the owner) and `gh auth login`:
      powershell -ExecutionPolicy Bypass -File infra\setup.ps1
  Every step is "get or create", so running it again only fixes drift. It never prints the OpenRouter key:
  the key is read from the local .env and stored only in the web app's Azure settings.

  Creates in subscription Voicagent_subscription (region westus2; the resource group itself sits in centralus):
    rg-voicecoach, asp-voicecoach (F1), app-voicecoach,                      (infra/main.bicep)
    appreg-voicecoach-web   - Microsoft sign-in; "assignment required"; only the owner assigned
    appreg-voicecoach-github - GitHub OIDC trust (production environment) -> Website Contributor on the app only
    budget-voicecoach        - $1/month, email at 50% and 100% of actual spend
  and in GitHub: environment "production" + repo variables AZURE_CLIENT_ID / AZURE_TENANT_ID /
  AZURE_SUBSCRIPTION_ID / AZURE_WEBAPP_NAME (IDs only, no secrets).
#>
[CmdletBinding()]
param(
    [string]$SubscriptionId = "1ed4c94a-d658-422a-ac4e-5859fd1d023c",
    [string]$Location = "westus2",   # free F1 quota exists here (it was 0 in centralus for this subscription)
    [string]$ResourceGroup = "rg-voicecoach",
    [string]$AppName = "app-voicecoach",
    [string]$PlanName = "asp-voicecoach",
    [string]$OwnerEmail = "sudhir.guleriya@outlook.com",
    [string]$GitHubRepo = "sudhirguleriya/Voice-Agent-English-Tutor",
    [int]$BudgetAmount = 1
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$work = Join-Path $env:TEMP "voicecoach-setup"
New-Item -ItemType Directory -Force $work | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding $false   # JSON files for az must not start with a BOM

function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

# Run az; fail loudly on a non-zero exit. (Arguments avoid | & < > : az.cmd passes them through cmd.exe.)
function Invoke-Az {
    $out = & az @args
    if ($LASTEXITCODE -ne 0) { throw "az $($args -join ' ') failed (exit $LASTEXITCODE)" }
    return $out
}
function Invoke-AzJson { $raw = Invoke-Az @args; if ($raw) { return ($raw -join "`n") | ConvertFrom-Json } }
# A JSON list as a real PowerShell array. (Windows PowerShell 5.1 turns "[]" into ONE item that is an empty array,
# so @(...) alone would report Count 1; piping through ForEach-Object enumerates it properly.)
function Invoke-AzList { $o = Invoke-AzJson @args; return , @($o | ForEach-Object { $_ }) }
function Write-JsonFile($name, $object) {
    $path = Join-Path $work $name
    [System.IO.File]::WriteAllText($path, ($object | ConvertTo-Json -Depth 10), $utf8)
    return $path
}

# Get or create an app registration (+ its service principal) by display name.
function Get-OrCreateAppRegistration($displayName, [string[]]$createArgs) {
    $apps = (Invoke-AzList ad app list --display-name $displayName --query "[].{appId:appId,id:id}" -o json)
    if ($apps.Count -gt 1) { throw "More than one app registration named $displayName; remove the extra ones." }
    if ($apps.Count -eq 0) {
        Write-Host "creating app registration $displayName"
        $app = Invoke-AzJson ad app create --display-name $displayName --sign-in-audience AzureADMyOrg @createArgs --query "{appId:appId,id:id}" -o json
    } else { $app = $apps[0] }
    $sps = (Invoke-AzList ad sp list --filter "appId eq '$($app.appId)'" --query "[].id" -o json)
    if ($sps.Count -eq 0) { $spId = Invoke-Az ad sp create --id $app.appId --query id -o tsv } else { $spId = $sps[0] }
    return [pscustomobject]@{ appId = $app.appId; objectId = $app.id; spId = $spId }
}

# ------------------------------------------------------------------ 1. subscription + providers + group
Step "Subscription"
Invoke-Az account set --subscription $SubscriptionId | Out-Null
$account = Invoke-AzJson account show --query "{name:name,tenantId:tenantId,user:user.name}" -o json
$tenantId = $account.tenantId
Write-Host "subscription: $($account.name)  tenant: $tenantId  signed in as: $($account.user)"
if ($account.user -ne $OwnerEmail) { Write-Warning "Signed in as $($account.user), not $OwnerEmail." }

Step "Resource providers (free)"
foreach ($ns in "Microsoft.Web", "Microsoft.Consumption") {
    Invoke-Az provider register --namespace $ns --wait | Out-Null
    Write-Host "$ns registered"
}

Step "Resource group $ResourceGroup"
if ((Invoke-Az group exists --name $ResourceGroup) -eq "true") {
    Write-Host "exists (location: $(Invoke-Az group show --name $ResourceGroup --query location -o tsv); a group only holds metadata)"
} else {
    Invoke-Az group create --name $ResourceGroup --location $Location --tags workload=voicecoach -o none
}

# ------------------------------------------------------------------ 2. sign-in app registration (owner only)
Step "Sign-in app registration appreg-voicecoach-web"
$callback = "https://$AppName.azurewebsites.net/.auth/login/aad/callback"
$web = Get-OrCreateAppRegistration "appreg-voicecoach-web" @("--web-redirect-uris", $callback, "--enable-id-token-issuance", "true")
Invoke-Az ad app update --id $web.appId --web-redirect-uris $callback --enable-id-token-issuance true | Out-Null
Invoke-Az ad sp update --id $web.spId --set appRoleAssignmentRequired=true | Out-Null
Write-Host "client id: $($web.appId); assignment required: on"

$ownerId = Invoke-Az ad signed-in-user show --query id -o tsv
$assigned = (Invoke-AzList rest --method GET --url "https://graph.microsoft.com/v1.0/servicePrincipals/$($web.spId)/appRoleAssignedTo" --query "value[].principalId" -o json)
if ($assigned -notcontains $ownerId) {
    $body = Write-JsonFile "assign.json" @{ principalId = $ownerId; resourceId = $web.spId; appRoleId = "00000000-0000-0000-0000-000000000000" }
    Invoke-Az rest --method POST --url "https://graph.microsoft.com/v1.0/servicePrincipals/$($web.spId)/appRoleAssignedTo" --headers "Content-Type=application/json" --body "@$body" -o none
    Write-Host "assigned the owner ($ownerId)"
} else { Write-Host "owner already assigned" }
$others = @($assigned | Where-Object { $_ -ne $ownerId })
if ($others.Count -gt 0) { Write-Warning "Other principals are assigned to the sign-in app: $($others -join ', ')" }

# ------------------------------------------------------------------ 3. Azure resources (Bicep)
Step "Plan + web app + sign-in settings (infra/main.bicep)"
$deploy = Invoke-AzJson deployment group create --resource-group $ResourceGroup --name voicecoach `
    --template-file (Join-Path $PSScriptRoot "main.bicep") `
    --parameters location=$Location appName=$AppName planName=$PlanName authClientId=$($web.appId) tenantId=$tenantId `
    --query "properties.outputs" -o json
$siteId = $deploy.siteId.value
Write-Host "web app: https://$($deploy.defaultHostName.value)"

# ------------------------------------------------------------------ 4. app settings (merged; the key never printed)
Step "App settings"
$envFile = Join-Path $repoRoot ".env"
$keyLine = Get-Content $envFile -ErrorAction Stop | Where-Object { $_ -match '^\s*OPENROUTER_API_KEY\s*=\s*(\S+)' } | Select-Object -First 1
if (-not $keyLine) { throw "OPENROUTER_API_KEY not found in $envFile" }
$apiKey = ($keyLine -split "=", 2)[1].Trim().Trim('"')
$settings = @(
    @{ name = "OPENROUTER_API_KEY"; value = $apiKey; slotSetting = $false },
    @{ name = "DATA_DIR"; value = "/home/data"; slotSetting = $false },
    @{ name = "SQLITE_JOURNAL_MODE"; value = "DELETE"; slotSetting = $false },
    @{ name = "ALLOWED_EMAILS"; value = $OwnerEmail; slotSetting = $false },
    @{ name = "SCM_DO_BUILD_DURING_DEPLOYMENT"; value = "true"; slotSetting = $false }
)
$settingsFile = Write-JsonFile "settings.json" $settings
try {
    Invoke-Az webapp config appsettings set --resource-group $ResourceGroup --name $AppName --settings "@$settingsFile" -o none
} finally { Remove-Item $settingsFile -Force -ErrorAction SilentlyContinue }
$apiKey = $null
Write-Host "set: OPENROUTER_API_KEY (hidden), DATA_DIR, SQLITE_JOURNAL_MODE, ALLOWED_EMAILS, SCM_DO_BUILD_DURING_DEPLOYMENT"

# ------------------------------------------------------------------ 5. GitHub deploy identity (OIDC, no secrets)
Step "GitHub deploy identity appreg-voicecoach-github"
$gh = Get-OrCreateAppRegistration "appreg-voicecoach-github" @()
# GitHub may present the subject by name ("repo:owner/repo:...") or, newer, with the owner's and repo's permanent
# numeric ids ("repo:owner@<ownerId>/repo@<repoId>:..."). Trust both forms; both are pinned to this repo's
# production environment only.
$ids = (& gh api "repos/$GitHubRepo" --jq '[.owner.login, .owner.id, .name, .id] | @tsv') -split "`t"
if ($LASTEXITCODE -ne 0 -or $ids.Count -ne 4) { throw "gh: could not read the repo ids" }
$subjects = [ordered]@{
    "github-production"     = "repo:${GitHubRepo}:environment:production"
    "github-production-ids" = "repo:$($ids[0])@$($ids[1])/$($ids[2])@$($ids[3]):environment:production"
}
$creds = (Invoke-AzList ad app federated-credential list --id $gh.appId --query "[].{name:name,subject:subject}" -o json)
foreach ($name in $subjects.Keys) {
    $existing = $creds | Where-Object { $_.name -eq $name }
    if ($existing -and $existing.subject -eq $subjects[$name]) { Write-Host "federated credential $name present"; continue }
    if ($existing) { Invoke-Az ad app federated-credential delete --id $gh.appId --federated-credential-id $name -o none }
    $fc = Write-JsonFile "fic-$name.json" @{ name = $name; issuer = "https://token.actions.githubusercontent.com"
        subject = $subjects[$name]; audiences = @("api://AzureADTokenExchange"); description = "GitHub Actions, production environment" }
    Invoke-Az ad app federated-credential create --id $gh.appId --parameters "@$fc" -o none
    Write-Host "federated credential $name created for $($subjects[$name])"
}

$roles = (Invoke-AzList role assignment list --assignee $gh.spId --scope $siteId --query "[].roleDefinitionName" -o json)
if ($roles -notcontains "Website Contributor") {
    for ($i = 1; $i -le 8; $i++) {   # a brand-new service principal can take a minute to be visible
        & az role assignment create --assignee-object-id $gh.spId --assignee-principal-type ServicePrincipal `
            --role "Website Contributor" --scope $siteId -o none
        if ($LASTEXITCODE -eq 0) { break }
        if ($i -eq 8) { throw "Could not assign Website Contributor" }
        Write-Host "waiting for the identity to propagate ($i)"; Start-Sleep -Seconds 15
    }
    Write-Host "Website Contributor on $AppName assigned"
} else { Write-Host "role already assigned" }

# ------------------------------------------------------------------ 6. GitHub environment + variables
Step "GitHub environment + variables ($GitHubRepo)"
# Only the main branch may deploy: Azure trusts this environment, so in a public repo it must not be usable from
# other branches (a workflow pushed to a branch, or workflow_dispatch on one, could otherwise get the Azure token).
$envBody = Write-JsonFile "env.json" @{ deployment_branch_policy = @{ protected_branches = $false; custom_branch_policies = $true } }
& gh api --method PUT "repos/$GitHubRepo/environments/production" --input $envBody --silent
if ($LASTEXITCODE -ne 0) { throw "gh: could not create the production environment" }
$branchRules = @(& gh api "repos/$GitHubRepo/environments/production/deployment-branch-policies" --jq ".branch_policies[].name")
if ($LASTEXITCODE -ne 0) { throw "gh: could not read the environment's branch rules" }
if ($branchRules -notcontains "main") {
    $ruleBody = Write-JsonFile "branch.json" @{ name = "main"; type = "branch" }
    & gh api --method POST "repos/$GitHubRepo/environments/production/deployment-branch-policies" --input $ruleBody --silent
    if ($LASTEXITCODE -ne 0) { throw "gh: could not restrict the environment to main" }
}
Write-Host "environment production: deployable from main only"
$vars = [ordered]@{ AZURE_CLIENT_ID = $gh.appId; AZURE_TENANT_ID = $tenantId; AZURE_SUBSCRIPTION_ID = $SubscriptionId; AZURE_WEBAPP_NAME = $AppName }
foreach ($k in $vars.Keys) {
    & gh variable set $k --body $vars[$k] --repo $GitHubRepo
    if ($LASTEXITCODE -ne 0) { throw "gh: could not set $k" }
}
Write-Host "variables set: $($vars.Keys -join ', ')"

# ------------------------------------------------------------------ 7. budget alert
Step "Budget budget-voicecoach ($BudgetAmount USD/month)"
$budgetUrl = "https://management.azure.com/subscriptions/$SubscriptionId/providers/Microsoft.Consumption/budgets/budget-voicecoach?api-version=2023-11-01"
# "does it exist?" check: a 404 is expected, so don't let its error text stop the script
$prev = $ErrorActionPreference; $ErrorActionPreference = "Continue"
& az rest --method GET --url $budgetUrl -o none 2>$null | Out-Null
$exists = ($LASTEXITCODE -eq 0); $ErrorActionPreference = $prev
if (-not $exists) {
    $start = (Get-Date).ToUniversalTime().ToString("yyyy-MM-01T00:00:00Z")
    $notify = { param($pct) @{ enabled = $true; operator = "GreaterThanOrEqualTo"; threshold = $pct; thresholdType = "Actual"; contactEmails = @($OwnerEmail) } }
    $budget = Write-JsonFile "budget.json" @{ properties = @{ category = "Cost"; amount = $BudgetAmount; timeGrain = "Monthly"
        timePeriod = @{ startDate = $start }; notifications = @{ actual50 = (& $notify 50); actual100 = (& $notify 100) } } }
    Invoke-Az rest --method PUT --url $budgetUrl --headers "Content-Type=application/json" --body "@$budget" -o none
    Write-Host "budget created (alerts to $OwnerEmail at 50% and 100%)"
} else { Write-Host "budget already exists" }

Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
Step "Done"
Write-Host "App: https://$AppName.azurewebsites.net  (sign in as $OwnerEmail)"
Write-Host "Next: push to main (or run the 'Deploy to Azure' workflow) to deploy the code."
