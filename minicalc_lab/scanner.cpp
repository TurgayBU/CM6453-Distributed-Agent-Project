/* scanner.cpp -- hand-written scanner for MiniCalc (GIVEN, do not change) */
#include <stdio.h>
#include <string.h>
#include <ctype.h>
#include "tokens.h"

char lexeme[256];
int  lineno = 1;

const char *tokName(int t) {
    static const char *names[] = {
        "EOF", "begin", "end", "print", "id", "num", ":=", ";",
        "+", "-", "*", "/", "%", "(", ")", "error"
    };
    return names[t];
}

int nextToken(void) {
    int c;
    for (;;) {                                   /* skip blanks and comments */
        c = getchar();
        if (c == '\n') { lineno++; continue; }
        if (c == ' ' || c == '\t' || c == '\r') continue;
        if (c == '/') {
            int d = getchar();
            if (d == '/') {                      /* comment to end of line */
                while ((c = getchar()) != '\n' && c != EOF) ;
                if (c == '\n') lineno++;
                continue;
            }
            ungetc(d, stdin);
            strcpy(lexeme, "/");
            return T_DIV;
        }
        break;
    }
    if (c == EOF) { strcpy(lexeme, "EOF"); return T_EOF; }

    int i = 0;
    if (isalpha(c)) {                            /* identifier or keyword */
        while (isalnum(c)) { if (i < 255) lexeme[i++] = (char)c; c = getchar(); }
        ungetc(c, stdin);
        lexeme[i] = '\0';
        if (strcmp(lexeme, "begin") == 0) return T_BEGIN;
        if (strcmp(lexeme, "end")   == 0) return T_END;
        if (strcmp(lexeme, "print") == 0) return T_PRINT;
        return T_ID;
    }
    if (isdigit(c)) {                            /* number */
        while (isdigit(c)) { if (i < 255) lexeme[i++] = (char)c; c = getchar(); }
        ungetc(c, stdin);
        lexeme[i] = '\0';
        return T_NUM;
    }
    lexeme[0] = (char)c; lexeme[1] = '\0';
    switch (c) {
    case ':': { int d = getchar();
                if (d == '=') { strcpy(lexeme, ":="); return T_ASSIGN; }
                ungetc(d, stdin); return T_ERROR; }
    case ';': return T_SEMI;
    case '+': return T_PLUS;
    case '-': return T_MINUS;
    case '*': return T_TIMES;
    case '%': return T_MOD;                      /* Task 3 */
    case '(': return T_LPAR;
    case ')': return T_RPAR;
    }
    return T_ERROR;
}
