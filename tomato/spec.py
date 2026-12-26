"""OpenAPI descriptions for the local Tomato Live API."""
import re


def ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def obj(properties, required=()):
    result = {"type": "object", "properties": properties}
    if required:
        result["required"] = list(required)
    return result


def build_openapi(routes):
    string = {"type": "string"}
    number = {"type": "number"}
    point = obj({"lat": {"type": "number", "minimum": -90, "maximum": 90},
                 "lng": {"type": "number", "minimum": -180, "maximum": 180}}, ("lat", "lng"))
    statuses = ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]
    schemas = {
        "Point": point,
        "CreateOrder": obj({"customer_id": string, "restaurant_id": string, "pickup": ref("Point"),
                            "dropoff": ref("Point"), "total": {"type": "number", "minimum": 0.01}},
                           ("customer_id", "restaurant_id", "pickup", "dropoff", "total")),
        "StatusUpdate": obj({"status": {"type": "string", "enum": statuses}}, ("status",)),
        "SupportQuestion": obj({"order_id": string, "question": string}, ("order_id", "question")),
        "DemoActors": obj({"riders": {"type": "integer", "minimum": 0, "maximum": 1000},
                           "restaurants": {"type": "integer", "minimum": 0, "maximum": 1000},
                           "customers": {"type": "integer", "minimum": 0, "maximum": 1000},
                           "near": ref("Point"), "rider_capacity": {"type": "integer", "minimum": 1, "maximum": 20}}, ("near",)),
        "Order": obj({"id": string, "customer_id": string, "restaurant_id": string,
                      "status": {"type": "string", "enum": statuses}, "total": number,
                      "paid": {"type": "integer", "enum": [0, 1]}, "rider_id": {"type": "string", "nullable": True},
                      "created_at": number, "updated_at": number, "pickup": ref("Point"), "dropoff": ref("Point")}),
        "Timeline": obj({"order_id": string, "status": {"type": "string", "enum": statuses},
                         "milestones": {"type": "array", "items": obj({"milestone": string, "at": number})},
                         "location_updates": {"type": "integer"},
                         **{name: {"type": "number", "nullable": True}
                            for name in ("dispatch_seconds", "delivery_seconds", "total_seconds")}}),
        "EventHistory": obj({
            "events": {"type": "array", "items": obj({
                "seq": {"type": "integer"}, "kind": string, "at": number,
                "data": {"type": "object", "additionalProperties": True}})},
            "next_after": {"type": "integer"}, "through": {"type": "integer"},
            "has_more": {"type": "boolean"}}),
        "Error": obj({"error": obj({"code": string, "message": string}, ("code", "message"))}, ("error",)),
    }
    requests = {"/api/orders": "CreateOrder", "/api/orders/{id}/status": "StatusUpdate",
                "/api/riders/{id}/location": "Point", "/api/support/ask": "SupportQuestion",
                "/api/eval/actors": "DemoActors"}
    paths = {}
    for path, method in routes.items():
        params = [{"name": name, "in": "path", "required": True, "schema": string}
                  for name in re.findall(r"\{(\w+)\}", path)]
        if path == "/api/orders":
            params.append({"name": "Idempotency-Key", "in": "header", "required": True, "schema": string})
        if path.endswith("/history"):
            params.extend([
                {"name": "after", "in": "query", "schema": {"type": "integer", "minimum": 0, "default": 0}},
                {"name": "through", "in": "query", "schema": {"type": "integer", "minimum": 0}},
                {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100}},
            ])
        success = {"description": "Successful response"}
        if path in ("/api/orders", "/api/orders/{id}", "/api/orders/{id}/status"):
            success["content"] = {"application/json": {"schema": ref("Order")}}
        if path.endswith("/track"):
            success["content"] = {"text/event-stream": {"schema": {"type": "string"}}}
        if path.endswith("/timeline"):
            success["content"] = {"application/json": {"schema": ref("Timeline")}}
        if path.endswith("/history"):
            success["content"] = {"application/json": {"schema": ref("EventHistory")}}
        error = {"description": "Request could not be completed", "content": {"application/json": {"schema": ref("Error")}}}
        responses = {"200": success, "400": error, "404": error, "409": error}
        if path in ("/api/orders", "/api/eval/actors"):
            responses["201"] = success
        operation = {"summary": f"{method} {path}", "parameters": params, "responses": responses}
        if method == "POST" and path in requests:
            operation["requestBody"] = {"required": True, "content": {"application/json": {"schema": ref(requests[path])}}}
        paths[path] = {method.lower(): operation}
    return {"openapi": "3.0.3", "info": {"title": "Tomato Live local API", "version": "0.2.0"},
            "paths": paths, "components": {"schemas": schemas}}
