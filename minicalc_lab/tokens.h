/* tokens.h -- token codes shared by the scanner and the interpreter */
#ifndef TOKENS_H
#define TOKENS_H

enum Token {
    T_EOF, T_BEGIN, T_END, T_PRINT, T_ID, T_NUM,
    T_ASSIGN, T_SEMI, T_PLUS, T_MINUS, T_TIMES, T_DIV, T_MOD,
    T_LPAR, T_RPAR, T_ERROR
};

extern char lexeme[];          /* text of the current token        */
extern int  lineno;            /* line number of the current token */
int         nextToken(void);   /* returns the next token code      */
const char *tokName(int t);    /* printable name of a token code   */

#endif
