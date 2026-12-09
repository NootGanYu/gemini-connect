extends SceneTree
## Read-only runtime inspection adapted from GoPeak's mcp_runtime_autoload.gd.
## See GOPEAK_LICENSE.txt. Gemini Connect starts this main loop explicitly; no TCP, game
## plugin, or project configuration required. The normal scene still loads.

const POLL_MSEC := 75
const METRICS := {
	"process_ms": Performance.TIME_PROCESS,
	"physics_ms": Performance.TIME_PHYSICS_PROCESS,
	"memory_bytes": Performance.MEMORY_STATIC,
	"objects": Performance.OBJECT_COUNT,
	"resources": Performance.OBJECT_RESOURCE_COUNT,
	"nodes": Performance.OBJECT_NODE_COUNT,
	"orphan_nodes": Performance.OBJECT_ORPHAN_NODE_COUNT,
	"render_objects": Performance.RENDER_TOTAL_OBJECTS_IN_FRAME,
	"draw_calls": Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME,
	"render_primitives": Performance.RENDER_TOTAL_PRIMITIVES_IN_FRAME,
}

var _folder := ""
var _poll_after := 0


func _initialize() -> void:
	_folder = OS.get_environment("GEMINI_CONNECT_GOPEAK_DIR")
	if OS.is_debug_build() and not _folder.is_empty():
		# SceneTree's process_frame still fires when the game has paused its nodes.
		process_frame.connect(_poll)
		# Godot loads an explicitly named scene with --script, but skips its
		# implicit project main scene. Restore that default when none was loaded.
		if current_scene == null:
			_start_project_scene.call_deferred()


func _start_project_scene() -> void:
	if current_scene != null:
		return
	var entry := str(ProjectSettings.get_setting("application/run/main_scene", ""))
	if entry.is_empty() or change_scene_to_file(entry) != OK:
		push_error("Gemini Connect runtime: project main scene could not be loaded. Set --scene explicitly.")
		quit(1)


func _poll() -> void:
	var now := Time.get_ticks_msec()
	if now < _poll_after:
		return
	_poll_after = now + POLL_MSEC
	var path := _folder.path_join("request.json")
	var claimed := _folder.path_join("processing.json")
	if not FileAccess.file_exists(path) or DirAccess.rename_absolute(path, claimed) != OK:
		return
	var req: Variant = JSON.parse_string(FileAccess.get_file_as_string(claimed))
	DirAccess.remove_absolute(claimed)
	if not req is Dictionary:
		return
	var result := _inspect(req)
	result["id"] = req.get("id")
	result["active_scene"] = str(current_scene.get_path()) if is_instance_valid(current_scene) else null
	result["paused"] = paused
	var tmp := _folder.path_join("reply.tmp")
	var file := FileAccess.open(tmp, FileAccess.WRITE)
	if file == null:
		return
	file.store_string(JSON.stringify(result))
	file.close()
	DirAccess.rename_absolute(tmp, _folder.path_join("reply.json"))


func _inspect(req: Dictionary) -> Dictionary:
	var params: Dictionary = req["params"]
	var cmd: String = req["command"]
	if cmd == "get_metrics":
		var data := {"fps": Engine.get_frames_per_second(), "headless": DisplayServer.get_name() == "headless"}
		for key: String in METRICS:
			var n := Performance.get_monitor(METRICS[key])
			data[key] = n * 1000.0 if key.ends_with("_ms") else int(n)
		return {"type": "metrics", "data": data}
	if cmd not in ["get_tree", "get_node"]:
		return {"type": "error", "message": "Unsupported read-only runtime command."}
	var node := root.get_node_or_null(NodePath(params["path"]))
	if node == null:
		return {"type": "error", "message": "Node not found: " + str(params["path"])}
	if cmd == "get_node":
		return _get_node(node, params["properties"])
	return _get_tree(node, int(params["depth"]), int(params["max_nodes"]))


func _summary(node: Node) -> Dictionary:
	var data := {"name": String(node.name), "type": node.get_class(), "path": str(node.get_path()),
		"child_count": node.get_child_count()}
	var script: Variant = node.get_script()
	if script != null:
		data["script"] = script.resource_path
	return data


func _get_tree(start: Node, depth: int, limit: int) -> Dictionary:
	var result := _summary(start)
	var queue: Array = [[start, result, 0]]
	var i := 0
	var truncated := false
	# Breadth-first so a large map cannot hide its top-level menu siblings.
	while i < queue.size():
		var current: Node = queue[i][0]
		var summary: Dictionary = queue[i][1]
		var level: int = queue[i][2]
		i += 1
		if level >= depth or current.get_child_count() == 0:
			continue
		var children: Array = []
		summary["children"] = children
		for j in current.get_child_count():
			if queue.size() >= limit:
				truncated = true
				break
			var child := current.get_child(j)
			var details := _summary(child)
			children.append(details)
			queue.append([child, details, level + 1])
	return {"type": "tree", "root": result, "nodes_returned": queue.size(), "truncated": truncated}


func _get_node(node: Node, names: Array) -> Dictionary:
	var data := _summary(node)
	var available: Array[String] = []
	var scripted: Array[String] = []
	for prop: Dictionary in node.get_property_list():
		var name: String = prop["name"]
		var usage: int = prop["usage"]
		if usage & PROPERTY_USAGE_SCRIPT_VARIABLE:
			scripted.append(name)
		elif usage & (PROPERTY_USAGE_STORAGE | PROPERTY_USAGE_EDITOR):
			available.append(name)
	if names.is_empty():
		data["script_properties"] = scripted.slice(0, 120)
		data["engine_properties"] = available.slice(0, 120)
		data["names_truncated"] = scripted.size() > 120 or available.size() > 120
	else:
		var props := {}
		var missing: Array = []
		for name: String in names:
			if name in scripted or name in available:
				props[name] = _value(node.get(name), 0)
			else:
				missing.append(name)
		data["properties"] = props
		data["unknown_properties"] = missing
	return {"type": "node", "data": data}


func _value(value: Variant, level: int) -> Variant:
	match typeof(value):
		TYPE_NIL, TYPE_BOOL, TYPE_INT:
			return value
		TYPE_FLOAT:
			return value if is_finite(value) else str(value)
		TYPE_STRING, TYPE_STRING_NAME:
			var s := str(value)
			return s if s.length() <= 256 else s.left(256) + "…"
		TYPE_VECTOR2, TYPE_VECTOR2I:
			return {"_type": type_string(typeof(value)), "x": value.x, "y": value.y}
		TYPE_VECTOR3, TYPE_VECTOR3I:
			return {"_type": type_string(typeof(value)), "x": value.x, "y": value.y, "z": value.z}
		TYPE_COLOR:
			return {"_type": "Color", "r": value.r, "g": value.g, "b": value.b, "a": value.a}
		TYPE_NODE_PATH:
			return {"_type": "NodePath", "path": str(value)}
	if value is Node and is_instance_valid(value):
		return {"_type": "Node", "class": value.get_class(), "path": str(value.get_path()) if value.is_inside_tree() else ""}
	if value is Resource:
		return {"_type": "Resource", "class": value.get_class(), "path": value.resource_path}
	if value is Array or value is Dictionary:
		var total: int = value.size()
		var items: Array = []
		var out := {"_type": type_string(typeof(value)), "size": total}
		if level < 2:
			for entry: Variant in value:
				if items.size() >= 8:
					break
				if value is Array:
					items.append(_value(entry, level + 1))
				else:
					items.append({"key": str(entry).left(96), "value": _value(value[entry], level + 1)})
			out["items"] = items
		out["truncated"] = items.size() < total
		return out
	if value is Object:
		return {"_type": "Object", "class": value.get_class() if is_instance_valid(value) else "freed"}
	if typeof(value) >= TYPE_PACKED_BYTE_ARRAY and typeof(value) <= TYPE_PACKED_VECTOR4_ARRAY:
		return {"_type": type_string(typeof(value)), "size": value.size()}
	return {"_type": type_string(typeof(value)), "value": str(value).left(256)}
