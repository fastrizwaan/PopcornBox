/*
 * Adapted from Ir2JRegAssignTransformer of dex2jar 2.4.28 (https://github.com/ThexXTURBOXx/dex2jar),
 * Copyright (c) the dex2jar authors, Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0).
 * Changed for PopcornBox: the class comment says how.
 */
package popcornbox.dex;

import com.googlecode.dex2jar.ir.IrMethod;
import com.googlecode.dex2jar.ir.expr.Local;
import com.googlecode.dex2jar.ir.expr.RefExpr;
import com.googlecode.dex2jar.ir.expr.Value;
import com.googlecode.dex2jar.ir.expr.Value.VT;
import com.googlecode.dex2jar.ir.stmt.LabelStmt;
import com.googlecode.dex2jar.ir.stmt.Stmt.ST;
import com.googlecode.dex2jar.ir.ts.Cfg;
import com.googlecode.dex2jar.ir.ts.Transformer;
import java.util.ArrayList;
import java.util.BitSet;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Gives each local its JVM variable, one variable for locals of the same type that are not alive together: dex2jar's
 * Ir2JRegAssignTransformer with bits for the locals alive at a statement and for those that must differ, where that
 * has an object for each. "this" is always 0 and not shared; long and double take two.
 */
final class SparseRegAssignTransformer implements Transformer {

    private static final class Reg {

        final BitSet excludes = new BitSet();

        final BitSet prefers = new BitSet();

        final char type;

        int reg = -1;

        int excluded;

        int preferred;

        Reg(char type) {
            this.type = type;
        }

        boolean isWide() {
            return type == 'J' || type == 'D';
        }

    }

    private static final Comparator<Reg> MOST_PREFERRED_FIRST = (o1, o2) -> o1.preferred != o2.preferred
            ? Integer.compare(o2.preferred, o1.preferred) : Integer.compare(o2.excluded, o1.excluded);

    @Override
    public void transform(IrMethod method) {
        if (method.locals.isEmpty()) {
            return;
        }
        Reg[] regs = new Reg[method.locals.size()];
        int index = 0;
        for (Local local : method.locals) {
            char type = local.valueType.charAt(0);
            local.lsIndex = index;
            regs[index++] = new Reg(type == '[' ? 'L' : type);
        }
        Cfg.createCFG(method);
        Reg[] args = findExcludes(method, regs);
        numberArguments(method, args);

        Map<Character, List<Reg>> groups = new HashMap<>();
        Map<Character, BitSet> sameType = new HashMap<>();
        for (int i = 0; i < regs.length; i++) {
            groups.computeIfAbsent(regs[i].type, k -> new ArrayList<>()).add(regs[i]);
            sameType.computeIfAbsent(regs[i].type, k -> new BitSet()).set(i);
        }
        for (Reg reg : regs) {
            reg.excludes.and(sameType.get(reg.type));
            reg.prefers.and(sameType.get(reg.type));
            reg.excluded = reg.excludes.cardinality();
            reg.preferred = reg.prefers.cardinality();
        }

        BitSet otherTypes = new BitSet();
        for (List<Reg> group : groups.values()) {
            group.sort(MOST_PREFERRED_FIRST);
            BitSet used = new BitSet();
            for (Reg reg : group) {
                if (reg.reg < 0) {
                    reg.reg = choose(reg, regs, args, otherTypes);
                }
                occupy(used, reg);
            }
            otherTypes.or(used);
        }
        for (Local local : method.locals) {
            local.lsIndex = regs[local.lsIndex].reg;
        }
    }

    /** @return the regs of "this" and the parameters; null for one that is not used */
    private static Reg[] findExcludes(IrMethod method, Reg[] regs) {
        int first = method.isStatic ? 0 : 1;
        Reg[] args = new Reg[method.args.length + first];
        LiveLocals live = new LiveLocals(method, null);
        live.visit((stmt, at, atNext) -> {
            if ((stmt.st != ST.ASSIGN && stmt.st != ST.IDENTITY) || stmt.getOp1().vt != VT.LOCAL) {
                return;
            }
            int index = ((Local) stmt.getOp1()).lsIndex;
            Reg left = regs[index];
            if (stmt.getNext() != null) {
                left.excludes.or(stmt.getNext().st == ST.LABEL ? live.at((LabelStmt) stmt.getNext()) : atNext);
            }
            if (stmt.exceptionHandlers != null) {
                for (LabelStmt handler : stmt.exceptionHandlers) {
                    left.excludes.or(live.at(handler));
                }
            }
            // The same variable saves a load and a store.
            Value value = stmt.getOp2();
            if (value.vt == VT.LOCAL) {
                int right = ((Local) value).lsIndex;
                left.prefers.set(right);
                regs[right].prefers.set(index);
            } else if (value.vt == VT.THIS_REF) {
                args[0] = left;
            } else if (value.vt == VT.PARAMETER_REF) {
                args[((RefExpr) value).parameterIndex + first] = left;
            }
        });
        for (int i = 0; i < regs.length; i++) {
            regs[i].excludes.clear(i);
            regs[i].prefers.clear(i);
            if (first == 1 && args[0] != null && regs[i] != args[0]) {
                args[0].excludes.set(i);
            }
        }
        for (int i = 0; i < regs.length; i++) {
            BitSet excludes = regs[i].excludes;
            for (int j = excludes.nextSetBit(0); j >= 0; j = excludes.nextSetBit(j + 1)) {
                regs[j].excludes.set(i);
            }
        }
        return args;
    }

    private static void numberArguments(IrMethod method, Reg[] args) {
        int i = 0;
        int index = 0;
        if (!method.isStatic) {
            if (args[0] != null) {
                args[0].reg = 0;
            }
            i = index = 1;
        }
        for (String type : method.args) {
            if (args[i] != null) {
                args[i].reg = index;
            }
            i++;
            index += "J".equals(type) || "D".equals(type) ? 2 : 1;
        }
    }

    private static void occupy(BitSet variables, Reg reg) {
        variables.set(reg.reg);
        if (reg.isWide()) {
            variables.set(reg.reg + 1);
        }
    }

    private static int choose(Reg reg, Reg[] regs, Reg[] args, BitSet otherTypes) {
        BitSet taken = (BitSet) otherTypes.clone();
        for (int i = reg.excludes.nextSetBit(0); i >= 0; i = reg.excludes.nextSetBit(i + 1)) {
            if (regs[i].reg >= 0) {
                occupy(taken, regs[i]);
            }
        }
        for (Reg arg : args) {
            if (arg != null && arg.type != reg.type) {
                occupy(taken, arg);
            }
        }
        BitSet preferred = new BitSet();
        for (int i = reg.prefers.nextSetBit(0); i >= 0; i = reg.prefers.nextSetBit(i + 1)) {
            if (regs[i].reg >= 0) {
                preferred.set(regs[i].reg);
            }
        }
        for (int i = preferred.nextSetBit(0); i >= 0; i = preferred.nextSetBit(i + 1)) {
            if (!taken.get(i) && !(reg.isWide() && taken.get(i + 1))) {
                return i;
            }
        }
        int variable = taken.nextClearBit(0);
        while (reg.isWide() && taken.get(variable + 1)) {
            variable = taken.nextClearBit(variable + 1);
        }
        return variable;
    }

}
