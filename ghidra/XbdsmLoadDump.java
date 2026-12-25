// Turns a raw module image dumped by `xbdsm remote dump-module` into a proper program: image
// base, one memory block per PE section with its permissions, functions from .pdata, and the
// import thunks and slots named (names from Xenia's export tables, via the dump's .json).
//
// Import the .bin as Raw Binary, language PowerPC:BE:64:A2ALT-32addr, no analysis yet, then run
// this script (argument: the dump's .json; default: the .bin's path with .json), then analyze.
// Headless: analyzeHeadless PROJDIR PROJ -import gh3.bin -loader BinaryLoader
//   -processor PowerPC:BE:64:A2ALT-32addr -noanalysis -postScript XbdsmLoadDump.java gh3.json
//
// Part of xbdsm (https://github.com/NinjaStyle82/xbdsm).
//@category xbdsm
import java.io.File;
import java.io.FileReader;
import java.util.*;

import com.google.gson.*;

import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.app.script.GhidraScript;
import ghidra.framework.options.Options;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.*;
import ghidra.program.model.symbol.*;

public class XbdsmLoadDump extends GhidraScript {

	@Override
	protected void run() throws Exception {
		File json = null;
		String[] args = getScriptArgs();
		if (args.length > 0) {
			json = new File(args[0]);
		}
		else if (currentProgram.getExecutablePath() != null) {
			String p = currentProgram.getExecutablePath().replaceFirst("^/([A-Za-z]:)", "$1");
			json = new File(p.replaceFirst("\\.[^.\\\\/]*$", "") + ".json");
		}
		if (json == null || !json.exists()) {
			json = askFile("The dump's .json (from xbdsm remote dump-module)", "Load");
		}
		JsonObject meta;
		try (FileReader r = new FileReader(json)) {
			meta = JsonParser.parseReader(r).getAsJsonObject();
		}
		long base = meta.get("base").getAsLong();
		Memory mem = currentProgram.getMemory();
		AddressSpace space = currentProgram.getAddressFactory().getDefaultAddressSpace();
		if (Arrays.asList(args).contains("helpers")) {
			// on a program loaded before: redo only the save/restore helpers and their fixup
			int n = registerHelpers(space, mem, currentProgram.getFunctionManager());
			println("xbdsm: " + n + " save/restore helpers named, call fixup " + FIXUP);
			return;
		}

		// .pdata gives every function's extent. Ghidra's non-returning discovery reads the
		// register save/restore helpers (each entry falls into the next) as never returning and
		// then cuts nearly every function short after its prologue, so it stays off.
		setAnalysisOption(currentProgram, "Non-Returning Functions - Discovered", "false");

		// image base
		if (mem.getMinAddress().getOffset() != base) {
			currentProgram.setImageBase(space.getAddress(base), true);
		}

		// one block per section; the header is its own block
		JsonArray secs = meta.getAsJsonArray("sections");
		TreeMap<Long, JsonObject> starts = new TreeMap<>();
		for (JsonElement e : secs) {
			JsonObject s = e.getAsJsonObject();
			starts.put(base + s.get("rva").getAsLong(), s);
		}
		for (long at : starts.keySet()) {
			Address a = space.getAddress(at);
			MemoryBlock b = mem.getBlock(a);
			if (b != null && !b.getStart().equals(a)) {
				mem.split(b, a);
			}
		}
		for (MemoryBlock b : mem.getBlocks()) {
			Map.Entry<Long, JsonObject> s = starts.floorEntry(b.getStart().getOffset());
			if (s == null || b.getStart().getOffset() < base) {
				b.setName("HEADER");
				b.setPermissions(true, false, false);
				continue;
			}
			JsonObject sec = s.getValue();
			String perms = sec.get("perms").getAsString();
			String name = sec.get("name").getAsString();
			try {
				b.setName(name.isEmpty() ? "sect" : name);
			}
			catch (Exception ex) {
				b.setName("sect_" + Long.toHexString(s.getKey()));
			}
			b.setPermissions(true, perms.charAt(1) == 'w', perms.charAt(2) == 'x');
			b.setComment("PE section " + name + " flags 0x" +
				Long.toHexString(sec.get("flags").getAsLong()));
		}

		SymbolTable st = currentProgram.getSymbolTable();
		FunctionManager fm = currentProgram.getFunctionManager();
		Listing listing = currentProgram.getListing();

		int helpers = 0;
		// .pdata: begin address, then PrologLength:8 | FunctionLength:22 | flags:2 (low bits up)
		int made = 0;
		if (meta.has("pdata") && !meta.get("pdata").isJsonNull()) {
			JsonArray pd = meta.getAsJsonArray("pdata");
			long rva = pd.get(0).getAsLong(), size = pd.get(1).getAsLong();
			Address p = space.getAddress(base + rva);
			AddressSet all = new AddressSet();
			List<long[]> funcs = new ArrayList<>();
			for (long o = 0; o + 8 <= size; o += 8) {
				long begin = mem.getInt(p.add(o)) & 0xFFFFFFFFL;
				long packed = mem.getInt(p.add(o + 4)) & 0xFFFFFFFFL;
				if (begin == 0) {
					break;
				}
				long len = ((packed >> 8) & 0x3FFFFF) * 4;
				if (len == 0) {
					continue;
				}
				funcs.add(new long[] { begin, len });
				all.add(space.getAddress(begin), space.getAddress(begin + len - 1));
			}
			// functions first, with .pdata's bodies, so disassembly and analysis can't run one
			// function into the next (tail calls end many of them with a plain b)
			monitor.initialize(funcs.size());
			monitor.setMessage("creating " + funcs.size() + " .pdata functions");
			for (long[] f : funcs) {
				monitor.checkCancelled();
				monitor.incrementProgress(1);
				Address a = space.getAddress(f[0]);
				if (fm.getFunctionAt(a) != null) {
					continue;
				}
				AddressSet body = new AddressSet(a, space.getAddress(f[0] + f[1] - 1));
				try {
					fm.createFunction(null, a, body, SourceType.ANALYSIS);
					made++;
				}
				catch (Exception ex) {
					println("  .pdata function at " + a + " not created: " + ex.getMessage());
				}
			}
			helpers = registerHelpers(space, mem, fm);
			monitor.setMessage("disassembling them");
			DisassembleCommand dis = new DisassembleCommand(all, all, true);
			dis.applyTo(currentProgram, monitor);
			// .pdata itself as data
			try {
				createLabel(p, "__pdata", true);
			}
			catch (Exception ex) {
			}
		}

		// imports: thunks become (thunk) functions named after the export; slots __imp_NAME
		int thunks = 0, slots = 0;
		for (JsonElement e : meta.getAsJsonArray("imports")) {
			JsonObject t = e.getAsJsonObject();
			if (t.get("name").isJsonNull()) {
				continue;
			}
			Address a = space.getAddress(t.get("address").getAsLong());
			String name = t.get("name").getAsString();
			disassemble(a);
			Function f = fm.getFunctionAt(a);
			if (f == null) {
				f = fm.createFunction(name, a, new AddressSet(a, a.add(15)), SourceType.IMPORTED);
			}
			else {
				f.setName(name, SourceType.IMPORTED);
			}
			f.addTag("xbdsm.src.import");
			f.addTag("xbdsm.conf.certain");
			f.setComment("[xbdsm] import (certain): thunk to " + t.get("module").getAsString() +
				" ordinal " + t.get("ordinal").getAsInt() + "; name from Xenia's export table");
			thunks++;
		}
		for (JsonElement e : meta.getAsJsonArray("import_slots")) {
			JsonObject t = e.getAsJsonObject();
			if (t.get("name").isJsonNull()) {
				continue;
			}
			Address a = space.getAddress(t.get("address").getAsLong());
			st.createLabel(a, "__imp_" + t.get("name").getAsString(), SourceType.IMPORTED);
			try {
				createDWord(a);
			}
			catch (Exception ex) {
			}
			slots++;
		}

		Options props = currentProgram.getOptions(Program.PROGRAM_INFO);
		props.setString("xbdsm module", meta.get("module").getAsString());
		if (meta.has("title_id") && !meta.get("title_id").isJsonNull()) {
			props.setString("xbdsm title id", meta.get("title_id").getAsString());
		}
		if (meta.has("timestamp") && !meta.get("timestamp").isJsonNull()) {
			props.setString("xbdsm module timestamp",
				String.format("%08X", meta.get("timestamp").getAsLong()));
		}
		println(String.format("xbdsm: base %08X, %d blocks, %d functions from .pdata, " +
			"%d save/restore helpers, %d import thunks, %d import slots named", base,
			mem.getBlocks().length, made, helpers, thunks, slots));
	}

	// The compiler's register save/restore helpers: one routine per register file whose entry
	// N saves (or restores) registers N..31, e.g. bl __savegprlr_25 in a prologue. Each entry
	// gets its own (returning) function; first words of the N=14 entry identify them:
	//   std r14,-0x98(r1) / ld r14,-0x98(r1) / stfd f14,-0x90(r12) / lfd f14,-0x90(r12)
	static final long[] HELPER_FIRST = { 0xF9C1FF68L, 0xE9C1FF68L, 0xD9CCFF70L, 0xC9CCFF70L };
	static final String[] HELPER_NAME = { "__savegprlr_", "__restgprlr_", "__savefpr_", "__restfpr_" };

	// For the decompiler the helpers do nothing it needs to see (they only spill or reload
	// callee-saved registers); without this it reads each call as returning a value in r3.
	static final String FIXUP = "xbox360_regsave";

	void addFixup() throws Exception {
		String xml = "<callfixup name=\"" + FIXUP + "\"><pcode><body><![CDATA[ r0 = r0; ]]>" +
			"</body></pcode></callfixup>";
		new ghidra.program.database.SpecExtension(currentProgram)
				.addReplaceCompilerSpecExtension(xml, monitor);
	}

	int registerHelpers(AddressSpace space, Memory mem, FunctionManager fm) throws Exception {
		addFixup();
		int n = 0;
		for (MemoryBlock b : mem.getBlocks()) {
			if (!b.isExecute() || !b.isInitialized()) {
				continue;
			}
			long start = b.getStart().getOffset(), end = b.getEnd().getOffset();
			for (long a = start; a + 18 * 4 <= end; a += 4) {
				long w = mem.getInt(space.getAddress(a)) & 0xFFFFFFFFL;
				for (int k = 0; k < HELPER_FIRST.length; k++) {
					if (w != HELPER_FIRST[k] || !helperRun(mem, space, a, HELPER_FIRST[k])) {
						continue;
					}
					// the routine's tail: up to its blr
					long tail = a + 18 * 4;
					while (tail < end && (mem.getInt(space.getAddress(tail)) & 0xFFFFFFFFL) != 0x4E800020L) {
						tail += 4;
					}
					List<Address> old = new ArrayList<>();
					fm.getFunctionsOverlapping(new AddressSet(space.getAddress(a),
						space.getAddress(tail))).forEachRemaining(f -> old.add(f.getEntryPoint()));
					for (Address o : old) {
						fm.removeFunction(o);
					}
					// GPR helpers have one more entry after r31: just the link register (and the
					// /GS stack cookie), for functions that save no GPRs: stw/lwz r12,-8(r1)
					long lrWord = k == 0 ? 0x9181FFF8L : 0x8181FFF8L;
					boolean lrEntry = k < 2 &&
						(mem.getInt(space.getAddress(a + 18 * 4)) & 0xFFFFFFFFL) == lrWord;
					for (int r = 14; r <= (lrEntry ? 32 : 31); r++) {
						Address e = space.getAddress(a + 4 * (r - 14));
						boolean lastEntry = r == (lrEntry ? 32 : 31);
						Address last = lastEntry ? space.getAddress(tail + 3) : e.add(3);
						Function f = fm.createFunction(HELPER_NAME[k] + (r == 32 ? "lr" : "" + r), e,
							new AddressSet(e, last), SourceType.ANALYSIS);
						f.setNoReturn(false);
						f.setCallFixup(FIXUP);
						n++;
					}
					disassemble(space.getAddress(a));
				}
			}
		}
		return n;
	}

	static boolean helperRun(Memory mem, AddressSpace space, long a, long first) throws Exception {
		// 18 instructions, the register field (bits 21-25) counting 14..31, the offset by 8
		for (int i = 0; i < 18; i++) {
			long w = mem.getInt(space.getAddress(a + 4 * i)) & 0xFFFFFFFFL;
			long want = (first & ~(0x1FL << 21)) | ((14L + i) << 21);
			want = (want & ~0xFFFFL) | ((first + 8L * i) & 0xFFFFL);
			if (w != want) {
				return false;
			}
		}
		return true;
	}
}
