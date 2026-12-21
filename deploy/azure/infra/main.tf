terraform {
  required_version = ">= 1.14, < 2.0"
  backend "azurerm" {
    container_name   = "tfstate"
    key              = "brief/production.tfstate"
    use_azuread_auth = true
  }
  required_providers {
    azapi = {
      source  = "Azure/azapi"
      version = "~> 2.0"
    }
  }
}

provider "azapi" {}

variable "subscription" { type = string }
variable "foundry_name" { type = string }

locals {
  root   = "/subscriptions/${var.subscription}/resourceGroups"
  region = "swedencentral"
  web_rg = "${local.root}/rg-nba-moa"
  ai_rg  = "${local.root}/rg-nba-maf-demo-20261218"
}

# Existing resources. Secrets, App Settings and user data remain outside Terraform.
resource "azapi_resource" "plan" {
  type      = "Microsoft.Web/serverfarms@2025-03-01"
  name      = "plan-nba-moa-free"
  parent_id = local.web_rg
  location  = local.region
  body = {
    kind       = "linux"
    sku        = { name = "F1", tier = "Free", capacity = 1 }
    properties = { reserved = true }
  }
  lifecycle {
    prevent_destroy = true
    # The imported ARM body also contains portal and platform-managed settings.
    # Check live attributes on refresh without writing that entire object back.
    ignore_changes = [body]
    postcondition {
      condition     = self.body.sku.name == "F1" && self.body.properties.reserved
      error_message = "Écart sur la configuration du brief. Vérifier la ressource avant publication."
    }
  }
}

resource "azapi_resource" "site" {
  type      = "Microsoft.Web/sites@2025-03-01"
  name      = "nba-moa-sven"
  parent_id = local.web_rg
  location  = local.region
  identity {
    type         = "SystemAssigned"
    identity_ids = []
  }
  body = {
    kind = "app,linux"
    properties = {
      httpsOnly    = true
      serverFarmId = azapi_resource.plan.id
    }
  }
  lifecycle {
    prevent_destroy = true
    # The imported ARM body also contains portal and platform-managed settings.
    # Check live attributes on refresh without writing that entire object back.
    ignore_changes = [body]
    postcondition {
      condition     = self.body.properties.httpsOnly && lower(self.body.properties.serverFarmId) == lower(azapi_resource.plan.id)
      error_message = "Écart sur la configuration du brief. Vérifier la ressource avant publication."
    }
  }
}

resource "azapi_resource" "foundry" {
  type      = "Microsoft.CognitiveServices/accounts@2026-11-15-preview"
  name      = var.foundry_name
  parent_id = local.ai_rg
  location  = local.region
  identity {
    type         = "SystemAssigned"
    identity_ids = []
  }
  body = {
    kind       = "AIServices"
    sku        = { name = "S0" }
    properties = { customSubDomainName = var.foundry_name, allowProjectManagement = true, disableLocalAuth = true }
  }
  lifecycle {
    prevent_destroy = true
    # The imported ARM body also contains portal and platform-managed settings.
    # Check live attributes on refresh without writing that entire object back.
    ignore_changes = [body]
    postcondition {
      condition     = self.body.properties.disableLocalAuth && self.body.properties.allowProjectManagement && self.body.sku.name == "S0"
      error_message = "Écart sur la configuration du brief. Vérifier la ressource avant publication."
    }
  }
}

resource "azapi_resource" "project" {
  type      = "Microsoft.CognitiveServices/accounts/projects@2026-11-15-preview"
  name      = "nba"
  parent_id = azapi_resource.foundry.id
  location  = local.region
  identity {
    type         = "SystemAssigned"
    identity_ids = []
  }
  body = {
    properties = { displayName = "NBA" }
  }
  lifecycle { prevent_destroy = true }
}

resource "azapi_resource" "review" {
  type      = "Microsoft.CognitiveServices/accounts/deployments@2026-11-15-preview"
  name      = "nba-review"
  parent_id = azapi_resource.foundry.id
  body = {
    sku        = { name = "GlobalStandard", capacity = 1 }
    properties = { model = { format = "OpenAI", name = "gpt-4.1-mini", version = "2025-04-14" } }
  }
  lifecycle {
    prevent_destroy = true
    # The imported ARM body also contains portal and platform-managed settings.
    # Check live attributes on refresh without writing that entire object back.
    ignore_changes = [body]
    postcondition {
      condition     = self.body.properties.model.name == "gpt-4.1-mini" && self.body.sku.capacity == 1 && self.body.properties.model.version == "2025-04-14"
      error_message = "Écart sur la configuration du brief. Vérifier la ressource avant publication."
    }
  }
}
