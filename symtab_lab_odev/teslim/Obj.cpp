// Obj.cpp -- object nodes of the MicroJava symbol table
#include "Obj.h"

// Stores kind, name and type. All other fields start with 0 / nullptr,
// so a new object is never linked to anything by accident.
Obj::Obj(int kind, const std::string& name, Struct* type) {
    this->kind = kind;
    this->name = name;
    this->type = type;
    next   = nullptr;
    val    = 0;
    adr    = 0;
    level  = 0;
    nPars  = 0;
    locals = nullptr;
}
