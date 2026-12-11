# Authentik -> Customization -> Property Mappings -> Scope Mapping
#   Name:       NetBird groups
#   Scope name: groups
# Emits the claim NetBird's JWT group sync reads. Must be a JSON array of strings.
return {"groups": [g.name for g in request.user.ak_groups.all()]}

# Variant: only pass the groups NetBird should know about
# ALLOWED = {"teachers", "students", "admins"}
# return {"groups": [g.name for g in request.user.ak_groups.all() if g.name in ALLOWED]}
