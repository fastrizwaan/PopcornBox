/*
 * Adapted from UnSSATransformer of dex2jar 2.4.28 (https://github.com/ThexXTURBOXx/dex2jar),
 * Copyright (c) the dex2jar authors, Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0).
 * Changed for PopcornBox: the class comment says how.
 */
package popcornbox.dex;

import com.googlecode.dex2jar.ir.IrMethod;
import com.googlecode.dex2jar.ir.expr.Local;
import com.googlecode.dex2jar.ir.expr.PhiExpr;
import com.googlecode.dex2jar.ir.expr.Value;
import com.googlecode.dex2jar.ir.expr.Value.VT;
import com.googlecode.dex2jar.ir.stmt.AssignStmt;
import com.googlecode.dex2jar.ir.stmt.JumpStmt;
import com.googlecode.dex2jar.ir.stmt.LabelStmt;
import com.googlecode.dex2jar.ir.stmt.Stmt;
import com.googlecode.dex2jar.ir.stmt.Stmt.ST;
import com.googlecode.dex2jar.ir.stmt.StmtList;
import com.googlecode.dex2jar.ir.stmt.Stmts;
import com.googlecode.dex2jar.ir.ts.Cfg;
import com.googlecode.dex2jar.ir.ts.Transformer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.BitSet;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Removes {@link PhiExpr}s, adding a=x on each way into their label: dex2jar's UnSSATransformer with the same result.
 * <p>
 * dex2jar keeps for every statement a value for each local assigned before it. A method of 23,000 instructions, which
 * plugins do have, takes gigabytes that way. Two things are read from all that, and worked out directly here: which
 * local a phi takes on each way into its label, and whether a phi's local is alive together with one it may take.
 */
final class SparseUnSSATransformer implements Transformer {

    @Override
    public void transform(IrMethod method) {
        if (method.phiLabels == null || method.phiLabels.isEmpty()) {
            return;
        }
        // Of two labels in a row with phis, the copies for the second would come before those for the first.
        for (LabelStmt phiLabel : method.phiLabels) {
            Stmt next = phiLabel.getNext();
            if (next != null && next.st == ST.LABEL && hasPhis((LabelStmt) next)) {
                method.stmts.insertAfter(phiLabel, Stmts.nNop());
            }
        }

        int index = 0;
        for (Local local : method.locals) {
            local.lsIndex = index++;
        }
        Cfg.createCFG(method);
        PhiSources sources = new PhiSources(method);
        separate(method, aliveWithPhis(method, new LiveLocals(method, sources)));
        insertCopies(method, sources);

        for (Stmt stmt : method.stmts) {
            stmt.frame = null;
        }
        for (LabelStmt label : method.phiLabels) {
            label.phis = null;
        }
        method.phiLabels = null;
    }

    private static boolean hasPhis(LabelStmt label) {
        return label.phis != null && !label.phis.isEmpty();
    }

    private static int index(AssignStmt assign) {
        return ((Local) assign.getOp1()).lsIndex;
    }

    /** For each local that a phi assigns, those that hold another value at the same time. */
    private static Map<Integer, BitSet> aliveWithPhis(IrMethod method, LiveLocals live) {
        Map<Integer, BitSet> with = new HashMap<>();
        BitSet phiLocals = new BitSet();
        for (LabelStmt label : method.phiLabels) {
            for (AssignStmt phi : label.phis) {
                phiLocals.set(index(phi));
                with.put(index(phi), new BitSet());
            }
        }
        live.visit((stmt, at, atNext) -> {
            if (stmt.st == ST.LABEL) {
                if (stmt.visited && hasPhis((LabelStmt) stmt)) {
                    for (AssignStmt phi : ((LabelStmt) stmt).phis) {
                        alive(index(phi), at, phiLocals, with);
                    }
                }
            } else if ((stmt.st == ST.ASSIGN || stmt.st == ST.IDENTITY) && stmt.getOp1().vt == VT.LOCAL) {
                int assigned = index((AssignStmt) stmt);
                Set<Stmt> tos = new HashSet<>();
                Cfg.collectTos(stmt, tos);
                for (Stmt to : tos) {
                    if (to == null || !to.visited) {
                        continue;
                    }
                    BitSet others = (BitSet) (to.st == ST.LABEL ? live.at((LabelStmt) to) : atNext).clone();
                    others.clear(assigned);
                    if (to.st == ST.LABEL && hasPhis((LabelStmt) to)) {
                        for (AssignStmt phi : ((LabelStmt) to).phis) {
                            others.clear(index(phi));
                        }
                    }
                    alive(assigned, others, phiLocals, with);
                }
            }
        });
        return with;
    }

    private static void alive(int local, BitSet others, BitSet phiLocals, Map<Integer, BitSet> with) {
        if (phiLocals.get(local)) {
            with.get(local).or(others);
        }
        for (int i = others.nextSetBit(0); i >= 0; i = others.nextSetBit(i + 1)) {
            if (phiLocals.get(i)) {
                with.get(i).set(local);
            }
        }
    }

    /**
     * Where a phi's local and one it may take are both alive, a=b would change the meaning:
     *
     * <pre>
     *                      L0:
     *                      a = phi(b, ... )
     *                      b = 234;
     *                      if a>0 goto L0: // a, b both live here
     * </pre>
     * <p>
     * So the phi gets a local of its own:
     *
     * <pre>
     *                      L0:
     *                      x = phi(b, ... )
     *                      a = x
     *                      b = 234;
     *                      if a>0 goto L0:
     * </pre>
     */
    private static void separate(IrMethod method, Map<Integer, BitSet> aliveWith) {
        for (LabelStmt label : method.phiLabels) {
            for (AssignStmt phi : label.phis) {
                Local a = (Local) phi.getOp1();
                BitSet others = aliveWith.get(a.lsIndex);
                boolean together = false;
                for (Value op : phi.getOp2().getOps()) {
                    together |= others.get(((Local) op).lsIndex);
                }
                if (!together) {
                    continue;
                }
                Local own = (Local) a.clone();
                phi.op1 = own;
                method.locals.add(own);
                Stmt copy = Stmts.nAssign(a, own);
                Stmt next = label.getNext();
                if (next != null && next.st == ST.IDENTITY && next.getOp2().vt == VT.EXCEPTION_REF) {
                    // a handler starts with the exception
                    method.stmts.insertAfter(next, copy);
                } else {
                    method.stmts.insertAfter(label, copy);
                }
            }
        }
    }

    private static void insertCopies(IrMethod method, PhiSources sources) {
        List<AssignStmt> copies = new ArrayList<>();
        for (LabelStmt label : method.phiLabels) {
            for (Stmt from : label.cfgFroms) {
                if (!from.visited) { // never reached
                    continue;
                }
                Local[] taken = sources.taken(label, from);
                for (int i = 0; i < taken.length; i++) {
                    Local a = (Local) label.phis.get(i).getOp1();
                    if (taken[i] != a) {
                        copies.add(Stmts.nAssign(a, taken[i]));
                    }
                }
                insertCopies(method.stmts, from, label, copies);
                copies.clear();
            }
        }
    }

    private static void insertCopies(StmtList stmts, Stmt from, LabelStmt label, List<AssignStmt> copies) {
        boolean before;
        if (from.exceptionHandlers != null && from.exceptionHandlers.contains(label)) {
            before = true;
        } else {
            switch (from.st) {
            case GOTO:
            case IF:
                before = ((JumpStmt) from).getTarget().equals(label);
                break;
            case TABLE_SWITCH:
            case LOOKUP_SWITCH:
                before = true;
                break;
            default:
                before = false;
                break;
            }
        }
        for (AssignStmt copy : copies) {
            if (before) {
                stmts.insertBefore(from, copy);
            } else {
                stmts.insertAfter(from, copy);
            }
        }
    }

    /**
     * Which local a phi takes on each way into its label: of those it lists, and its own, the one assigned last on the
     * first way found to where it comes from.
     */
    private static final class PhiSources implements Cfg.FrameVisitor<PhiSources.Arrival>, Cfg.TravelCallBack,
            LiveLocals.PhiReads {

        /** The first way found to a label: when each local that is still needed was assigned on it. */
        private static final class Arrival {

            final int time;

            int[] assignedAt; // in the order of the bits at the label

            Arrival(int time, int[] assignedAt) {
                this.time = time;
                this.assignedAt = assignedAt;
            }

        }

        /** For statements that are not labels: these are walked right after the one before. */
        private static final Arrival FOLLOWS = new Arrival(0, null);

        private static final int NEVER = -1;

        private final LiveLocals needed;

        private final Map<LabelStmt, Map<Stmt, Local[]>> taken = new HashMap<>();

        /** By an exception, which finds the locals as they were before the statement. */
        private final Map<LabelStmt, Map<Stmt, Local[]>> takenThrowing = new HashMap<>();

        // Where the walk is.

        private final int[] assignedAt;

        private int time;

        private Stmt at;

        private Stmt executed;

        PhiSources(IrMethod method) {
            needed = new LiveLocals(method, (label, from, throwing, live) -> {
                for (AssignStmt phi : label.phis) {
                    live.set(index(phi));
                    for (Value op : phi.getOp2().getOps()) {
                        live.set(((Local) op).lsIndex);
                    }
                }
            });
            assignedAt = new int[method.locals.size()];
            Arrays.fill(assignedAt, NEVER);
            Cfg.dfs(method.stmts, this);
        }

        Local[] taken(LabelStmt label, Stmt from) {
            return taken.get(label).get(from);
        }

        @Override
        public void add(LabelStmt label, Stmt from, boolean throwing, BitSet live) {
            Map<Stmt, Local[]> ways = (throwing ? takenThrowing : taken).get(label);
            Local[] locals = ways == null ? null : ways.get(from);
            if (locals != null) {
                for (Local local : locals) {
                    live.set(local.lsIndex);
                }
            }
        }

        /** What a label needs from before it: also its phis' own locals, which they set there. */
        private BitSet neededAt(LabelStmt label) {
            BitSet at = (BitSet) needed.at(label).clone();
            if (hasPhis(label)) {
                for (AssignStmt phi : label.phis) {
                    at.set(index(phi));
                }
            }
            return at;
        }

        private void moveTo(Stmt stmt, Arrival arrival) {
            if (at == stmt) {
                return;
            }
            at = stmt;
            if (arrival == FOLLOWS) {
                time++;
                return;
            }
            time = arrival.time;
            if (stmt.st != ST.LABEL) { // the first statement
                return;
            }
            Arrays.fill(assignedAt, NEVER);
            if (arrival.assignedAt != null) {
                BitSet locals = neededAt((LabelStmt) stmt);
                int n = 0;
                for (int i = locals.nextSetBit(0); i >= 0; i = locals.nextSetBit(i + 1)) {
                    assignedAt[i] = arrival.assignedAt[n++];
                }
                arrival.assignedAt = null;
            }
        }

        @Override
        public Arrival initFirstFrame(Stmt first) {
            return new Arrival(0, null);
        }

        @Override
        public Arrival exec(Arrival arrival, Stmt stmt) {
            moveTo(stmt, arrival);
            Cfg.travel(stmt, this, false);
            executed = stmt;
            return arrival;
        }

        @Override
        public Local onUse(Local local) {
            return local;
        }

        @Override
        public Local onAssign(Local local, AssignStmt as) {
            assignedAt[local.lsIndex] = time;
            return local;
        }

        @Override
        public Arrival merge(Arrival source, Arrival known, Stmt from, Stmt to) {
            moveTo(from, source);
            if (to.st != ST.LABEL) {
                return FOLLOWS;
            }
            LabelStmt label = (LabelStmt) to;
            if (hasPhis(label)) {
                Local[] locals = new Local[label.phis.size()];
                for (int i = 0; i < locals.length; i++) {
                    locals[i] = latest(label.phis.get(i));
                }
                if (executed != from) {
                    takenThrowing.computeIfAbsent(label, k -> new HashMap<>()).put(from, locals);
                }
                taken.computeIfAbsent(label, k -> new HashMap<>()).put(from, locals);
            }
            if (known != null) {
                return known;
            }
            BitSet live = neededAt(label);
            int[] times = new int[live.cardinality()];
            int n = 0;
            for (int i = live.nextSetBit(0); i >= 0; i = live.nextSetBit(i + 1)) {
                times[n++] = assignedAt[i];
            }
            if (hasPhis(label)) {
                for (AssignStmt phi : label.phis) {
                    times[live.get(0, index(phi)).cardinality()] = time + 1;
                }
            }
            return new Arrival(time + 1, times);
        }

        private Local latest(AssignStmt phi) {
            Local latest = (Local) phi.getOp1();
            int when = assignedAt[latest.lsIndex];
            for (Value op : phi.getOp2().getOps()) {
                Local local = (Local) op;
                if (assignedAt[local.lsIndex] > when) {
                    latest = local;
                    when = assignedAt[local.lsIndex];
                }
            }
            if (when == NEVER) {
                throw new IllegalStateException("nothing to take for " + phi);
            }
            return latest;
        }

    }

}
