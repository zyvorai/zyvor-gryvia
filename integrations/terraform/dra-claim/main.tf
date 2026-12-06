terraform {
  required_version = ">= 1.5.0"
  required_providers {
    kubernetes = {
      source = "hashicorp/kubernetes"
      version = ">= 2.25, < 4.0"
    }
  }
}

variable "namespace" {
  type = string
  validation {
    condition = length(var.namespace) <= 63 && can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?$", var.namespace))
    error_message = "Namespace must be a DNS label."
  }
}

variable "name" {
  type = string
  validation {
    condition = length(var.name) <= 63 && can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?$", var.name))
    error_message = "Name must be a DNS label."
  }
}

variable "device_class" {
  type = string
  validation {
    condition = length(var.device_class) <= 253 && can(regex("^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$", var.device_class))
    error_message = "Supply an existing DeviceClass name."
  }
}

variable "gpu_count" {
  type = number
  default = 1
  validation {
    condition = var.gpu_count >= 1 && var.gpu_count <= 32 && floor(var.gpu_count) == var.gpu_count
    error_message = "GPU count must be an integer between 1 and 32."
  }
}

resource "kubernetes_manifest" "claim" {
  manifest = {
    apiVersion = "resource.k8s.io/v1"
    kind = "ResourceClaim"
    metadata = {
      name = var.name
      namespace = var.namespace
    }
    spec = {
      devices = {
        requests = [{
          name = "gpu"
          exactly = {
            deviceClassName = var.device_class
            allocationMode = "ExactCount"
            count = var.gpu_count
          }
        }]
      }
    }
  }
}

output "claim_name" {
  value = var.name
  depends_on = [kubernetes_manifest.claim]
}

output "namespace" {
  value = var.namespace
}
