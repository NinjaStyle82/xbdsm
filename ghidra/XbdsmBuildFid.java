// Builds a Ghidra FunctionID database (.fidb) from the xbdsm-labeled functions of the current
// program (tag xbdsm.src.*), so Ghidra's Function ID analyzer names the same code in other
// games and title updates. Only names go in, with their FID hashes: no code.
//
// Low-confidence AI guesses are left out by default; pass "all" to include them.
// Arguments: [out.fidb] [library-name] [all]
//   out.fidb defaults to the bundled database, xbdsm/data/symbols/<TITLE>.fidb.
//   library-name defaults to "xbdsm-<title id>"; the version is the module timestamp.
// Attach the result in Ghidra: Tools > Function ID > Attach existing FidDb..., then run the
// Function ID analyzer (Analysis > One Shot > Function ID) on the other program.
//
// Part of xbdsm (https://github.com/NinjaStyle82/xbdsm).
//@category xbdsm
import java.io.File;
import java.util.*;

import generic.stl.Pair;
import ghidra.app.script.GhidraScript;
import ghidra.feature.fid.db.*;
import ghidra.feature.fid.hash.FidHashQuad;
import ghidra.feature.fid.service.FidPopulateResult;
import ghidra.feature.fid.service.FidService;
import ghidra.framework.options.Options;
import ghidra.program.model.listing.*;

public class XbdsmBuildFid extends GhidraScript {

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
		// default: beside the bundled symbol file, xbdsm/data/symbols/<TITLE>.fidb
		File out = args.length > 0 && args[0].toLowerCase().endsWith(".fidb") ? new File(args[0])
				: bundled(".fidb");
		if (out == null) {
			out = askFile("FidDb to create", "Create");
		}
		// the rest: [library-name] [all], after the optional .fidb path
		List<String> rest = new ArrayList<>(Arrays.asList(args));
		if (!rest.isEmpty() && rest.get(0).toLowerCase().endsWith(".fidb")) {
			rest.remove(0);
		}
		boolean all = rest.remove("all");
		Options props = currentProgram.getOptions(Program.PROGRAM_INFO);
		String title = props.getString("xbdsm title id", "unknown");
		String stamp = props.getString("xbdsm module timestamp", "0");
		String lib = !rest.isEmpty() ? rest.get(0) : "xbdsm-" + title;
		if (currentProgram.isChanged()) {
			throw new IllegalStateException("save the program first: the FID service reads it " +
				"from the project");
		}

		// createNewFidDatabase writes the packed form that Ghidra attaches
		if (out.exists()) {
			out.delete();
		}
		FidFileManager mgr = FidFileManager.getInstance();
		mgr.createNewFidDatabase(out);
		FidFile ff = mgr.addUserFidFile(out);
		int[] kept = { 0 }, dropped = { 0 };
		try (FidDB db = ff.getFidDB(true)) {
			FidService svc = new FidService();
			FidFilter filter = new FidFilter(currentProgram.getLanguageID().toString(), "", "");
			java.util.function.Predicate<Pair<Function, FidHashQuad>> labeled = p -> {
				Function f = p.first;
				String src = null, conf = null;
				for (var t : f.getTags()) {
					if (t.getName().startsWith("xbdsm.src.")) {
						src = t.getName().substring(10);
					}
					if (t.getName().startsWith("xbdsm.conf.")) {
						conf = t.getName().substring(11);
					}
				}
				boolean ok = src != null && !src.equals("import") &&
					(all || !(src.equals("ai-guess") && "low".equals(conf)));
				if (ok) {
					kept[0]++;
				}
				else {
					dropped[0]++;
				}
				return ok;
			};
			FidPopulateResult r = svc.createNewLibraryFromPrograms(db, lib, stamp, title,
				List.of(currentProgram.getDomainFile()), labeled, filter, null, null, monitor);
			db.saveDatabase("xbdsm " + lib, monitor);
			println("xbdsm: library " + lib + " " + stamp + ": " + r.getTotalAttempted() +
				" functions seen, " + r.getTotalAdded() + " added, " + r.getTotalExcluded() +
				" excluded");
		}
		finally {
			mgr.removeUserFile(ff);
		}
		println("xbdsm: wrote " + out);
	}
}
