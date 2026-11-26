// Scope.cpp -- scope nodes of the MicroJava symbol table
#include "Scope.h"

// An empty scope: no enclosing scope, no objects, no variables.
// openScope() sets outer afterwards.
Scope::Scope() {
    outer  = nullptr;
    locals = nullptr;
    nVars  = 0;
}
