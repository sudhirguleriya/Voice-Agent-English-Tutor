// Voice Coach on Azure App Service: free F1 Linux plan + one Python web app.
// Deployed by infra/setup.ps1 into resource group rg-voicecoach (subscription Voicagent_subscription).
// App settings are NOT set here: Bicep would replace the whole list on every run and wipe the OpenRouter key,
// so setup.ps1 merges them in afterwards.
// Sign-in (Easy Auth) IS set here: Microsoft sign-in required for every request, using the app registration
// "appreg-voicecoach-web" (created by setup.ps1, which passes its client id). No client secret: sign-in uses the
// OpenID Connect ID-token flow, so there is no secret to store or rotate.

@description('Azure region')
param location string = 'westus2' // F1 quota was 0 in centralus for this subscription

@description('Web app name (globally unique, becomes <name>.azurewebsites.net)')
param appName string = 'app-voicecoach'

@description('App Service plan name')
param planName string = 'asp-voicecoach'

@description('Client (application) id of the sign-in app registration appreg-voicecoach-web')
param authClientId string

@description('Microsoft Entra tenant id')
param tenantId string = subscription().tenantId

resource plan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: planName
  location: location
  kind: 'linux'
  sku: {
    name: 'F1'
    tier: 'Free'
  }
  properties: {
    reserved: true // Linux
  }
}

resource site 'Microsoft.Web/sites@2023-12-01' = {
  name: appName
  location: location
  kind: 'app,linux'
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    clientAffinityEnabled: false
    siteConfig: {
      linuxFxVersion: 'PYTHON|3.13'
      // one worker: sessions and caches live in memory; long timeout keeps WebSocket sessions alive
      appCommandLine: 'gunicorn -w 1 -k uvicorn.workers.UvicornWorker --bind=0.0.0.0:8000 --timeout 600 app.main:app'
      webSocketsEnabled: true
      alwaysOn: false // not available on F1
      minTlsVersion: '1.2'
      scmMinTlsVersion: '1.2'
      ftpsState: 'Disabled'
      http20Enabled: true
    }
  }
}

// No password-based (basic auth) publishing: deploys use Microsoft Entra / OIDC only.
resource ftpPolicy 'Microsoft.Web/sites/basicPublishingCredentialsPolicies@2023-12-01' = {
  parent: site
  name: 'ftp'
  properties: {
    allow: false
  }
}

resource scmPolicy 'Microsoft.Web/sites/basicPublishingCredentialsPolicies@2023-12-01' = {
  parent: site
  name: 'scm'
  properties: {
    allow: false
  }
}

// Free logging: app + HTTP logs on the app's own file system (log stream in the portal / `az webapp log tail`).
resource logs 'Microsoft.Web/sites/config@2023-12-01' = {
  parent: site
  name: 'logs'
  properties: {
    applicationLogs: {
      fileSystem: {
        level: 'Information'
      }
    }
    httpLogs: {
      fileSystem: {
        enabled: true
        retentionInDays: 3
        retentionInMb: 35
      }
    }
    detailedErrorMessages: {
      enabled: false
    }
    failedRequestsTracing: {
      enabled: false
    }
  }
}

// Owner-only sign-in: every request without a Microsoft sign-in is sent to the login page. Which accounts may sign
// in at all is decided by the app registration ("assignment required", only the owner assigned).
resource auth 'Microsoft.Web/sites/config@2023-12-01' = {
  parent: site
  name: 'authsettingsV2'
  properties: {
    platform: {
      enabled: true
      runtimeVersion: '~1'
    }
    globalValidation: {
      requireAuthentication: true
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureactivedirectory'
    }
    httpSettings: {
      requireHttps: true
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          openIdIssuer: '${environment().authentication.loginEndpoint}${tenantId}/v2.0'
          clientId: authClientId
        }
        validation: {
          allowedAudiences: [
            authClientId
            'api://${authClientId}'
          ]
        }
      }
    }
    login: {
      tokenStore: {
        enabled: true
      }
    }
  }
}

output defaultHostName string = site.properties.defaultHostName
output siteId string = site.id
