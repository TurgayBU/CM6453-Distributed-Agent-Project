// my_test.cpp -- my own extra test with a different program
// (not part of the submission, only to check the table myself)
//
//  program Library
//    final int max = 25;
//    class Book { int id; char[] title; int year; }
//    Book b;
//    int count;
//  {
//    void add(int id, char k) int n; { ... }
//    void main() int count; Book[] shelf; { ... }
//  }
#include <cstdio>
#include "Tab.h"
#include "Errors.h"
#include "Dump.h"

static const char* b(bool x) { return x ? "true" : "false"; }

int main() {
    Tab::init();
    Obj* prog = Tab::insert(Obj::Prog, "Library", Tab::noType);
    Tab::openScope();

    Obj* mx = Tab::insert(Obj::Con, "max", Tab::intType);
    mx->val = 25;

    Struct* book = new Struct(Struct::Class);
    Tab::insert(Obj::Type, "Book", book);
    Tab::openScope();
    Tab::insert(Obj::Var, "id", Tab::intType);
    Tab::insert(Obj::Var, "title", new Struct(Struct::Arr, Tab::charType));
    Tab::insert(Obj::Var, "year", Tab::intType);
    book->fields  = Tab::curScope->locals;
    book->nFields = Tab::curScope->nVars;
    Tab::closeScope();

    Tab::insert(Obj::Var, "b", book);
    Tab::insert(Obj::Var, "count", Tab::intType);

    Obj* add = Tab::insert(Obj::Meth, "add", Tab::noType);
    Tab::openScope();
    Tab::insert(Obj::Var, "id", Tab::intType);      // same name as the field: ok
    Tab::insert(Obj::Var, "k", Tab::charType);
    add->nPars = Tab::curScope->nVars;
    Tab::insert(Obj::Var, "n", Tab::intType);
    Tab::insert(Obj::Var, "k", Tab::intType);       // error: k declared twice
    add->locals = Tab::curScope->locals;
    Tab::closeScope();

    Obj* mainM = Tab::insert(Obj::Meth, "main", Tab::noType);
    Tab::openScope();
    mainM->nPars = Tab::curScope->nVars;
    Tab::insert(Obj::Var, "count", Tab::intType);   // hides the global count
    Struct* shelfType = new Struct(Struct::Arr, book);
    Tab::insert(Obj::Var, "shelf", shelfType);
    mainM->locals = Tab::curScope->locals;

    std::printf("--- find from inside main ---\n");
    const char* names[] = { "count", "shelf", "max", "Book", "chr", "n" };
    for (const char* nm : names) {
        Obj* o = Tab::find(nm);
        std::printf("find(%s) -> ", nm);
        if (o == Tab::noObj) std::printf("noObj\n"); else dumpObj(o, 0);
    }

    std::printf("--- findField ---\n");
    Obj* f = Tab::findField("year", book);
    std::printf("findField(year) -> "); dumpObj(f, 0);
    f = Tab::findField("count", book);
    std::printf("findField(count) -> %s\n", f == Tab::noObj ? "noObj" : f->name.c_str());

    std::printf("--- types ---\n");
    Struct* shelf2 = new Struct(Struct::Arr, book);
    Struct* other  = new Struct(Struct::Class);     // another class
    Struct* lenPar = Tab::lenObj->locals->type;
    std::printf("Book[] equals Book[]        = %s\n", b(shelfType->equals(shelf2)));
    std::printf("Book equals other class     = %s\n", b(book->equals(other)));
    std::printf("null compatible Book[]      = %s\n", b(Tab::nullType->compatibleWith(shelfType)));
    std::printf("null assignable to Book     = %s\n", b(Tab::nullType->assignableTo(book)));
    std::printf("Book assignable to null     = %s\n", b(book->assignableTo(Tab::nullType)));
    std::printf("Book[] assignable len-param = %s\n", b(shelfType->assignableTo(lenPar)));
    std::printf("int assignable to char      = %s\n", b(Tab::intType->assignableTo(Tab::charType)));

    Tab::closeScope();                 // main
    dumpScope("--- global scope of Library");
    prog->locals = Tab::curScope->locals;
    Tab::closeScope();                 // program
    std::printf("level after closing Library: %d\n", Tab::curLevel);
    std::printf("errors: %d\n", errorCount);
    return 0;
}
