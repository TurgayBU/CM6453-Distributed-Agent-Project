/* calc.cpp -- MiniCalc interpreter built from an L-attributed grammar
 *
 *   Attribute            Kind         Implemented as
 *   -----------------    -----------  ---------------------------------
 *   Expr/Term/Factor.val synthesized  return value (Value)
 *   ExprT/TermT.inh      inherited    parameter    (Value)
 *   ExprT/TermT.syn      synthesized  return value (Value)
 *   .ok                  synthesized  field of Value (false = error already reported)
 *   env (symbol table)   inherited +  global table, updated in Stmt
 *                        synthesized
 *   post (bonus)         synthesized  emitted left to right into postBuf
 *
 * Build:  g++ -std=c++17 -Wall -Wextra -o calc calc.cpp scanner.cpp
 * Run:    ./calc [-p] < program.mc
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "tokens.h"

/* ------------------------------------------------------------ attributes */
struct Value {
    int  v;      /* the value, meaningful only if ok          */
    bool ok;     /* false: a semantic error was already reported */
};

static Value makeValue(int v)   { Value r; r.v = v; r.ok = true;  return r; }
static Value errorValue(void)   { Value r; r.v = 0; r.ok = false; return r; }

/* ------------------------------------------------------------ symbol table (GIVEN) */
#define MAX_VARS 100
#define MAX_NAME 32

struct Symbol { char name[MAX_NAME]; int value; };
static Symbol symtab[MAX_VARS];
static int    nsyms = 0;

static Symbol *lookup(const char *name) {
    for (int i = 0; i < nsyms; i++)
        if (strcmp(symtab[i].name, name) == 0) return &symtab[i];
    return NULL;
}

static void assign(const char *name, int value) {
    Symbol *s = lookup(name);
    if (s == NULL) {
        if (nsyms == MAX_VARS) { printf("too many variables\n"); exit(2); }
        s = &symtab[nsyms++];
        strncpy(s->name, name, MAX_NAME - 1);
        s->name[MAX_NAME - 1] = '\0';
    }
    s->value = value;
}

/* ------------------------------------------------------------ parser helpers (GIVEN) */
static int tok;                                   /* lookahead token */
static void next(void) { tok = nextToken(); }

static void syntaxError(const char *expected) {
    printf("line %d: syntax error: expected %s, found '%s'\n", lineno, expected, lexeme);
    exit(1);                                      /* no recovery in this lab */
}

static void match(int t) {
    if (tok == t) { next(); return; }
    char buf[32];
    snprintf(buf, sizeof buf, "'%s'", tokName(t));
    syntaxError(buf);
}

static int semErrors = 0;
static void semanticError(int line, const char *msg, const char *name) {
    if (name) printf("line %d: semantic error: %s '%s'\n", line, msg, name);
    else      printf("line %d: semantic error: %s\n", line, msg);
    semErrors++;
}

/* ------------------------------------------------------------ bonus: postfix */
static bool postfixMode = false;
static char postBuf[4096];
static void emit(const char *s) {
    if (strlen(postBuf) + strlen(s) + 2 >= sizeof postBuf) return;  /* silently truncate */
    strcat(postBuf, s);
    strcat(postBuf, " ");
}

/* ------------------------------------------------------------ the grammar */
static void  StmtList(void);
static void  Stmt(void);
static Value Expr(void);
static Value ExprT(Value inh);
static Value Term(void);
static Value TermT(Value inh);
static Value Factor(void);

/* 1  Program -> begin StmtList end */
static void Program(void) {
    match(T_BEGIN);
    StmtList();
    match(T_END);
    match(T_EOF);
}

/* 2  StmtList -> Stmt ; StmtList      3  StmtList -> eps   (FOLLOW = { end }) */
static void StmtList(void) {
    while (tok == T_ID || tok == T_PRINT) {       /* tail recursion as a loop */
        Stmt();
        match(T_SEMI);
    }
    if (tok != T_END) syntaxError("a statement or 'end'");
}

/* 4  Stmt -> id := Expr     env_out = env_in[id <- Expr.val]  (only if Expr.ok)
 * 5  Stmt -> print Expr     output Expr.val                   (only if Expr.ok) */
static void Stmt(void) {
    if (tok == T_ID) {
        char name[MAX_NAME];                      /* copy NOW: next() overwrites lexeme */
        strncpy(name, lexeme, MAX_NAME - 1);
        name[MAX_NAME - 1] = '\0';
        next();
        match(T_ASSIGN);
        postBuf[0] = '\0';
        Value e = Expr();
        if (e.ok) assign(name, e.v);
    } else if (tok == T_PRINT) {
        next();
        postBuf[0] = '\0';
        Value e = Expr();
        if (e.ok) {
            if (postfixMode) printf("%s= %d\n", postBuf, e.v);
            else             printf("%d\n", e.v);
        }
    } else {
        syntaxError("a statement");
    }
}

/* 6  Expr -> Term ExprT       ExprT.inh = Term.val ; Expr.val = ExprT.syn */
static Value Expr(void) {
    Value t = Term();
    return ExprT(t);
}

/* 7  ExprT -> + Term ExprT1   ExprT1.inh = ExprT.inh + Term.val ; ExprT.syn = ExprT1.syn
 * 8  ExprT -> - Term ExprT1   ExprT1.inh = ExprT.inh - Term.val ; ExprT.syn = ExprT1.syn
 * 9  ExprT -> eps             ExprT.syn  = ExprT.inh                       (FOLLOW = { ; ) }) */
static Value ExprT(Value inh) {
    if (tok == T_PLUS || tok == T_MINUS) {
        int op = tok;
        next();
        Value t = Term();
        emit(op == T_PLUS ? "+" : "-");
        Value r;
        if (inh.ok && t.ok) r = makeValue(op == T_PLUS ? inh.v + t.v : inh.v - t.v);
        else                r = errorValue();
        return ExprT(r);
    }
    if (tok == T_SEMI || tok == T_RPAR) return inh;          /* eps */
    syntaxError("'+', '-', ';' or ')'");
    return inh;                                               /* not reached */
}

/* 10 Term -> Factor TermT     TermT.inh = Factor.val ; Term.val = TermT.syn */
static Value Term(void) {
    Value f = Factor();
    return TermT(f);
}

/* 11 TermT -> * Factor TermT1  TermT1.inh = TermT.inh * Factor.val
 * 12 TermT -> / Factor TermT1  TermT1.inh = TermT.inh / Factor.val  (error if Factor.val == 0)
 * 12b TermT -> % Factor TermT1 TermT1.inh = TermT.inh % Factor.val  (error if Factor.val == 0)  [Task 3]
 * 13 TermT -> eps              TermT.syn  = TermT.inh            (FOLLOW = { + - ; ) }) */
static Value TermT(Value inh) {
    if (tok == T_TIMES || tok == T_DIV || tok == T_MOD) {
        int op = tok;
        int opLine = lineno;                       /* line of the operator */
        next();
        Value f = Factor();
        emit(op == T_TIMES ? "*" : op == T_DIV ? "/" : "%");
        Value r;
        if (!inh.ok || !f.ok) {
            r = errorValue();                      /* already reported: stay silent */
        } else if (op == T_DIV && f.v == 0) {
            semanticError(opLine, "division by zero", NULL);
            r = errorValue();
        } else if (op == T_MOD && f.v == 0) {      /* Task 3 */
            semanticError(opLine, "modulo by zero", NULL);
            r = errorValue();
        } else if (op == T_TIMES) {
            r = makeValue(inh.v * f.v);
        } else if (op == T_DIV) {
            r = makeValue(inh.v / f.v);
        } else {
            r = makeValue(inh.v % f.v);
        }
        return TermT(r);
    }
    if (tok == T_PLUS || tok == T_MINUS || tok == T_SEMI || tok == T_RPAR) return inh;  /* eps */
    syntaxError("an operator, ';' or ')'");
    return inh;                                               /* not reached */
}

/* 14 Factor -> ( Expr )   Factor.val = Expr.val
 * 15 Factor -> id         Factor.val = lookup(env, id.name)   (error if undefined)
 * 16 Factor -> num        Factor.val = num.lexval
 * 17 Factor -> - Factor1   Factor.val = -Factor1.val ; Factor.ok = Factor1.ok ;
 *                          Factor.post = Factor1.post || "neg"                  [Task 4] */
static Value Factor(void) {
    if (tok == T_LPAR) {
        next();
        Value e = Expr();
        match(T_RPAR);
        return e;
    }
    if (tok == T_ID) {
        Symbol *s = lookup(lexeme);
        Value r;
        if (s) r = makeValue(s->value);
        else { semanticError(lineno, "undefined variable", lexeme); r = errorValue(); }
        emit(lexeme);
        next();
        return r;
    }
    if (tok == T_NUM) {
        Value r = makeValue(atoi(lexeme));
        emit(lexeme);
        next();
        return r;
    }
    if (tok == T_MINUS) {                          /* 17: unary minus (Task 4) */
        next();
        Value f = Factor();
        emit("neg");                               /* after its operand, like a binary operator */
        if (f.ok) return makeValue(-f.v);
        return errorValue();                       /* already reported: stay silent */
    }
    syntaxError("'(', '-', id or num");
    return errorValue();                                      /* not reached */
}

/* ------------------------------------------------------------ main (GIVEN) */
int main(int argc, char *argv[]) {
    if (argc > 1 && strcmp(argv[1], "-p") == 0) postfixMode = true;
    next();
    Program();
    if (semErrors > 0) {
        printf("%d semantic error(s)\n", semErrors);
        return 1;
    }
    return 0;
}
