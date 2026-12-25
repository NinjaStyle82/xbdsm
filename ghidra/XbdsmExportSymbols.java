// Writes the current program's xbdsm-labeled functions (tag xbdsm.src.*) to a symbol file, with
// each function's FID hashes so XbdsmApplySymbols.java can find it in other games by code.
// Merges with the file if it exists: entries are keyed by address, Ghidra's name/tags/comment win.
// A function renamed without xbdsm tags is left out, so no name goes in without its source; tag
// it (xbdsm.src.<source>, xbdsm.conf.<confidence>) to include it.
//
// Arguments: [symbol-file.json]   (default: the bundled xbdsm/data/symbols/<TITLE>.json)
//
// Part of xbdsm (https://github.com/NinjaStyle82/xbdsm).
//@category xbdsm
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;

import com.google.gson.*;

import ghidra.app.script.GhidraScript;
import ghidra.feature.fid.hash.FidHashQuad;
import ghidra.feature.fid.service.FidService;
import ghidra.framework.options.Options;
import ghidra.program.model.listing.*;

public class XbdsmExportSymbols extends GhidraScript {

	/** xbdsm/data/symbols in the checkout this script is in (the database bundled with xbdsm) */
	File bundled(String ext) {
		String title = currentProgram.getOptions(Program.PROGRAM_INFO).getString("xbdsm title id", null);
		if (title == null) {
			return null;
		}
		File repo = getSourceFile().getParentFile().getParentFile().getFile(false);
		return new File(repo, "xbdsm/data/symbols/" + title.toUpperCase() + ext);
	}

	@Override
	protected void run() throws Exception {
		String[] args = getScriptArgs();
		// default: the bundled database for this program's title (merged by address)
		File file = args.length > 0 ? new File(args[0]) : bundled(".json");
		if (file == null) {
			file = askFile("xbdsm symbol file", "Export");
		}
		JsonObject db = new JsonObject();
		if (file.exists()) {
			try (Reader r = new InputStreamReader(new FileInputStream(file), StandardCharsets.UTF_8)) {
				db = JsonParser.parseReader(r).getAsJsonObject();
			}
		}
		Options props = currentProgram.getOptions(Program.PROGRAM_INFO);
		db.addProperty("format", "xbdsm-symbols/1");
		put(db, "title_id", props.getString("xbdsm title id", null));
		put(db, "module", props.getString("xbdsm module", null));
		put(db, "module_timestamp", props.getString("xbdsm module timestamp", null));
		db.addProperty("language", currentProgram.getLanguageID().toString());

		Map<String, JsonObject> old = new LinkedHashMap<>();
		if (db.has("functions")) {
			for (JsonElement e : db.getAsJsonArray("functions")) {
				JsonObject o = e.getAsJsonObject();
				old.put(o.get("address").getAsString().toUpperCase(), o);
			}
		}
		FidService fid = new FidService();
		TreeMap<Long, JsonObject> out = new TreeMap<>();
		int hashed = 0;
		for (Function f : currentProgram.getFunctionManager().getFunctions(true)) {
			monitor.checkCancelled();
			String src = null, conf = null;
			for (var t : f.getTags()) {
				if (t.getName().startsWith("xbdsm.src.")) {
					src = t.getName().substring(10);
				}
				if (t.getName().startsWith("xbdsm.conf.")) {
					conf = t.getName().substring(11);
				}
			}
			if (src == null) {
				continue;
			}
			long a = f.getEntryPoint().getOffset();
			String key = String.format("%08X", a);
			JsonObject o = old.getOrDefault(key, new JsonObject());
			o.addProperty("address", key);
			o.addProperty("name", f.getName());
			o.addProperty("source", src);
			o.addProperty("confidence", conf != null ? conf : "low");
			String c = f.getComment();
			if (c != null && c.startsWith("[xbdsm]")) {
				int i = c.indexOf("): ");
				if (i > 0) {
					o.addProperty("note", c.substring(i + 3).trim());
				}
			}
			o.addProperty("size", f.getBody().getNumAddresses());
			FidHashQuad q = f.isThunk() ? null : fid.hashFunction(f);
			if (q != null) {
				JsonObject h = new JsonObject();
				h.addProperty("full", String.format("%016x", q.getFullHash()));
				h.addProperty("specific", String.format("%016x", q.getSpecificHash()));
				h.addProperty("units", q.getCodeUnitSize());
				o.add("fid", h);
				hashed++;
			}
			else {
				o.remove("fid");
			}
			out.put(a, o);
		}
		JsonArray arr = new JsonArray();
		out.values().forEach(arr::add);
		db.add("functions", arr);
		Gson gson = new GsonBuilder().setPrettyPrinting().disableHtmlEscaping().create();
		try (Writer w = new OutputStreamWriter(new FileOutputStream(file), StandardCharsets.UTF_8)) {
			w.write(gson.toJson(db).replace("\r\n", "\n"));
			w.write("\n");
		}
		println(String.format("xbdsm: %d labeled functions written to %s (%d with FID hashes)",
			out.size(), file, hashed));
	}

	static void put(JsonObject o, String k, String v) {
		if (v != null) {
			o.addProperty(k, v);
		}
	}
}
