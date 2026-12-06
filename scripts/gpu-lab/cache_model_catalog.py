"""Tenant-scoped OpenAI model listing from configured permissions."""
def catalog(tenant,permissions):
    return {"object":"list","data":[{"id":m,"object":"model","owned_by":"gryvia"} for m in sorted(set(permissions.get(tenant,())))]}
