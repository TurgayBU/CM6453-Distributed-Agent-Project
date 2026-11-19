#!/bin/sh
# Task 2: each experiment is applied to a fresh copy of the original solution.
cd "$(dirname "$0")/.."
run() {  # $1 = name, $2 = python replace script, $3 = test, $4 = flags
    d=experiments/$1; rm -rf $d; mkdir -p $d
    cp original/calc.cpp original/scanner.cpp original/tokens.h $d/
    python3 -c "$2" $d/calc.cpp
    diff -u original/calc.cpp $d/calc.cpp > $d/change.diff
    g++ -std=c++17 -Wall -Wextra -o $d/calc $d/calc.cpp $d/scanner.cpp 2> $d/build.log
    ./$d/calc $4 < tests/$3.mc > $d/output.txt 2>&1; echo "exit code: $?" >> $d/output.txt
}
R='import sys;p=sys.argv[1];s=open(p).read();'
W='open(p,"w").write(s)'
run task2a "${R}a='if (e.ok) assign(name, e.v);';assert a in s;s=s.replace(a,'if (e.ok) assign(lexeme, e.v);');$W" t1_basic
run task2b "${R}o='''        if (!inh.ok || !f.ok) {
            r = errorValue();                      /* already reported: stay silent */
        } else if (op == T_DIV && f.v == 0) {
            semanticError(opLine, \"division by zero\", NULL);
            r = errorValue();
        } else {''';n='''        if (op == T_DIV && f.v == 0) {
            semanticError(opLine, \"division by zero\", NULL);
            r = errorValue();
        } else if (!inh.ok || !f.ok) {
            r = errorValue();                      /* already reported: stay silent */
        } else {''';assert o in s;s=s.replace(o,n);$W" t2_errors
run task2c "${R}o='''        next();
        Value t = Term();
        emit(op == T_PLUS ? \"+\" : \"-\");''';n='''        next();
        emit(op == T_PLUS ? \"+\" : \"-\");
        Value t = Term();''';assert o in s;s=s.replace(o,n);$W" t3_postfix -p
run task2d "${R}o='''    if (tok == T_PLUS || tok == T_MINUS || tok == T_SEMI || tok == T_RPAR) return inh;  /* eps */
    syntaxError(\"an operator, ';' or ')'\");
    return inh;                                               /* not reached */''';n='''    return inh;                                               /* eps, no check */''';assert o in s;s=s.replace(o,n);$W" t4_syntax
