// Applies an xbdsm symbol file (symbols/<TITLEID>.json) to the current program.
//
// Each entry has an address, a name, a source (import / engine-table / confirmed-live /
// string-xref / ai-guess), a confidence and, once exported from Ghidra, the function's FID hashes.
// Entries go on by address when the program is the same build (title ID and module timestamp in
// the file match the program's, as set by XbdsmLoadDump.java), and by FID full hash otherwise,
// so a database built on one game names the same library and engine code in another. A hash that
// several functions share in the database or in the program is skipped (it can't say which).
//
// Names keep their provenance: tags xbdsm.src.<source> and xbdsm.conf.<confidence>, and a
// comment "[xbdsm] <source> (<confidence>): <note>". By-hash matches add "matched by FID hash
// from <title>" and lower confidence one step. Existing user names are left alone unless the
// argument "overwrite" is given.
//
// Arguments: [symbol-file.json] [address|hash|auto] [overwrite] [dry]   (default: auto)
// Without a .json first, the bundled xbdsm/data/symbols/<TITLE>.json for this program is used.
//
// Part of xbdsm (https://github.com/NinjaStyle82/xbdsm).
//@category xbdsm
import java.io.File;
import java.io.FileReader;
import java.util.*;

import com.google.gson.*;

import ghidra.app.script.GhidraScript;
import ghidra.feature.fid.hash.FidHashQuad;
import ghidra.feature.fid.service.FidService;
import ghidra.framework.options.Options;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.SourceType;

public class XbdsmApplySymbols extends GhidraScript {

	static final String[] CONF = { "certain", "high", "medium", "low" };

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
		// the file is optional: without one, the bundled database for this program's title
		int first = args.length > 0 && args[0].toLowerCase().endsWith(".json") ? 1 : 0;
		File file = first == 1 ? new File(args[0]) : bundled(".json");
		if (file == null || !file.exists()) {
			file = askFile("xbdsm symbol file", "Apply");
		}
		String mode = "auto";
		boolean overwrite = false, dry = false;
		for (int i = first; i < args.length; i++) {
			switch (args[i]) {
				case "address", "hash", "auto" -> mode = args[i];
				case "overwrite" -> overwrite = true;
				case "dry" -> dry = true;
				default -> throw new IllegalArgumentException("unknown argument " + args[i]);
			}
		}
		JsonObject db;
		try (FileReader r = new FileReader(file)) {
			db = JsonParser.parseReader(r).getAsJsonObject();
		}
		String dbTitle = str(db, "title_id"), dbStamp = str(db, "module_timestamp");
		Options props = currentProgram.getOptions(Program.PROGRAM_INFO);
		String title = props.getString("xbdsm title id", null);
		String stamp = props.getString("xbdsm module timestamp", null);
		if (mode.equals("auto")) {
			boolean same = dbTitle != null && dbTitle.equalsIgnoreCase(title) &&
				(dbStamp == null || stamp == null || dbStamp.equalsIgnoreCase(stamp));
			mode = same ? "address" : "hash";
		}
		println("xbdsm: applying " + file.getName() + " (" + dbTitle + ") to " +
			currentProgram.getName() + " (" + title + ") by " + mode);

		FunctionManager fm = currentProgram.getFunctionManager();
		AddressSpace space = currentProgram.getAddressFactory().getDefaultAddressSpace();
		JsonArray funcs = db.getAsJsonArray("functions");

		Map<Long, Function> byHash = new HashMap<>();
		Map<Long, Integer> dbHashCount = new HashMap<>();
		if (mode.equals("hash")) {
			for (JsonElement e : funcs) {
				Long h = fullHash(e.getAsJsonObject());
				if (h != null) {
					dbHashCount.merge(h, 1, Integer::sum);
				}
			}
			FidService fid = new FidService();
			Set<Long> dup = new HashSet<>();
			monitor.initialize(fm.getFunctionCount());
			monitor.setMessage("hashing functions");
			for (Function f : fm.getFunctions(true)) {
				monitor.checkCancelled();
				monitor.incrementProgress(1);
				if (f.isThunk() || f.isExternal()) {
					continue;
				}
				FidHashQuad q = fid.hashFunction(f);
				if (q == null) {
					continue;
				}
				long h = q.getFullHash();
				if (!dbHashCount.containsKey(h)) {
					continue;
				}
				if (byHash.containsKey(h)) {
					dup.add(h);
				}
				byHash.put(h, f);
			}
			for (long h : dup) {
				byHash.remove(h);
			}
		}

		int applied = 0, skippedUser = 0, missing = 0, ambiguous = 0, withHash = 0;
		Map<String, Integer> bySource = new TreeMap<>();
		for (JsonElement e : funcs) {
			monitor.checkCancelled();
			JsonObject s = e.getAsJsonObject();
			String name = s.get("name").getAsString();
			String source = s.get("source").getAsString();
			String conf = s.get("confidence").getAsString();
			String note = str(s, "note");
			Function f;
			if (mode.equals("address")) {
				Address a = space.getAddress(Long.parseUnsignedLong(s.get("address").getAsString(), 16));
				f = fm.getFunctionAt(a);
				if (f == null && !dry) {
					disassemble(a);
					f = createFunction(a, null);
				}
			}
			else {
				Long h = fullHash(s);
				if (h == null) {
					continue;
				}
				withHash++;
				if (dbHashCount.getOrDefault(h, 0) > 1) {
					ambiguous++;
					continue;
				}
				f = byHash.get(h);
				if (f != null) {
					conf = lower(conf);
					note = "matched by FID hash from " + dbTitle + " " + s.get("address").getAsString() +
						(note != null ? "; " + note : "");
				}
			}
			if (f == null) {
				missing++;
				continue;
			}
			if (!overwrite && f.getSymbol().getSource() == SourceType.USER_DEFINED &&
				!f.getName().equals(name) && !hasXbdsmTag(f)) {
				skippedUser++;
				continue;
			}
			applied++;
			bySource.merge(source, 1, Integer::sum);
			if (dry) {
				continue;
			}
			SourceType st = source.equals("import") ? SourceType.IMPORTED : SourceType.USER_DEFINED;
			try {
				f.setName(name, st);
			}
			catch (Exception ex) {
				println("  can't name " + f.getEntryPoint() + " " + name + ": " + ex.getMessage());
				continue;
			}
			for (var t : new ArrayList<>(f.getTags())) {
				if (t.getName().startsWith("xbdsm.")) {
					f.removeTag(t.getName());
				}
			}
			f.addTag("xbdsm.src." + source);
			f.addTag("xbdsm.conf." + conf);
			f.setComment("[xbdsm] " + source + " (" + conf + ")" + (note != null ? ": " + note : ""));
		}
		println(String.format("xbdsm: %d of %d entries applied %s%s; %d not found, %d kept " +
			"(user names), %d ambiguous hashes%s", applied, funcs.size(), bySource,
			dry ? " (dry run)" : "", missing, skippedUser, ambiguous,
			mode.equals("hash") ? "; " + withHash + " entries had hashes" : ""));
	}

	static boolean hasXbdsmTag(Function f) {
		return f.getTags().stream().anyMatch(t -> t.getName().startsWith("xbdsm."));
	}

	static String lower(String conf) {
		for (int i = 0; i < CONF.length - 1; i++) {
			if (CONF[i].equals(conf)) {
				return CONF[i + 1];
			}
		}
		return conf;
	}

	static String str(JsonObject o, String k) {
		return o.has(k) && !o.get(k).isJsonNull() ? o.get(k).getAsString() : null;
	}

	static Long fullHash(JsonObject s) {
		if (!s.has("fid") || s.get("fid").isJsonNull()) {
			return null;
		}
		String h = s.getAsJsonObject("fid").get("full").getAsString();
		return Long.parseUnsignedLong(h.replaceFirst("^0x", ""), 16);
	}
}
