// Tab.cpp -- the MicroJava symbol table
#include "Tab.h"
#include "Errors.h"

Scope*  Tab::curScope = nullptr;
int     Tab::curLevel = 0;
Struct* Tab::noType   = nullptr;
Struct* Tab::intType  = nullptr;
Struct* Tab::charType = nullptr;
Struct* Tab::nullType = nullptr;
Obj*    Tab::noObj    = nullptr;
Obj*    Tab::chrObj   = nullptr;
Obj*    Tab::ordObj   = nullptr;
Obj*    Tab::lenObj   = nullptr;

// new scope inside the current one
void Tab::openScope() {
    Scope* s = new Scope();
    s->outer = curScope;
    curScope = s;
    curLevel++;
}

// back to the enclosing scope.
// The objects are NOT deleted: the parser has already saved the list
// in Obj::locals or Struct::fields and later phases still need it.
void Tab::closeScope() {
    curScope = curScope->outer;
    curLevel--;
}

Obj* Tab::insert(int kind, const std::string& name, Struct* type) {
    Obj* obj = new Obj(kind, name, type);

    // 1. variables get the next free address in this scope and the level
    if (kind == Obj::Var) {
        obj->adr = curScope->nVars;
        curScope->nVars++;
        obj->level = curLevel;
    }

    // 2. + 3. walk to the end of the list and check for duplicates on the way.
    //         Only the current scope is checked (outer names are just hidden).
    bool duplicate = false;
    Obj* last = nullptr;
    for (Obj* p = curScope->locals; p != nullptr; p = p->next) {
        if (p->name == name) duplicate = true;
        last = p;
    }
    if (duplicate) error(name + " declared twice");   // insert it anyway

    // append at the end so the list stays in declaration order
    if (last == nullptr) curScope->locals = obj;
    else                 last->next = obj;

    return obj;
}

// innermost scope first, then the enclosing ones
Obj* Tab::find(const std::string& name) {
    for (Scope* s = curScope; s != nullptr; s = s->outer)
        for (Obj* p = s->locals; p != nullptr; p = p->next)
            if (p->name == name) return p;
    error(name + " is undeclared");
    return noObj;
}

// search the field list of a class type
Obj* Tab::findField(const std::string& name, Struct* type) {
    if (type != nullptr)
        for (Obj* p = type->fields; p != nullptr; p = p->next)
            if (p->name == name) return p;
    error(name + " is not a field");
    return noObj;
}

// helper for init(): a predeclared method with one parameter,
// built the same way the parser builds a user method
static Obj* predeclMethod(const std::string& name, Struct* resType,
                          const std::string& parName, Struct* parType) {
    Obj* m = Tab::insert(Obj::Meth, name, resType);
    Tab::openScope();
    Tab::insert(Obj::Var, parName, parType);
    m->nPars  = Tab::curScope->nVars;
    m->locals = Tab::curScope->locals;
    Tab::closeScope();
    return m;
}

// builds the universe (level -1)
void Tab::init() {
    curScope = nullptr;
    curLevel = -2;
    openScope();                       // universe -> curLevel = -1

    noType   = new Struct(Struct::None);
    intType  = new Struct(Struct::Int);
    charType = new Struct(Struct::Char);
    nullType = new Struct(Struct::Class);

    noObj = new Obj(Obj::Var, "???", noType);   // not inserted anywhere

    insert(Obj::Type, "int",  intType);
    insert(Obj::Type, "char", charType);
    Obj* nullObj = insert(Obj::Con, "null", nullType);
    nullObj->val = 0;

    chrObj = predeclMethod("chr", charType, "i",   intType);
    ordObj = predeclMethod("ord", intType,  "ch",  charType);
    lenObj = predeclMethod("len", intType,  "arr", new Struct(Struct::Arr, noType));
}
