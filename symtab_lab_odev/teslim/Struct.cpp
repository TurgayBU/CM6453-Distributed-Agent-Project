// Struct.cpp -- structure (type) nodes of the MicroJava symbol table
#include "Struct.h"
#include "Tab.h"

Struct::Struct(int kind) {
    this->kind = kind;
    elemType = nullptr;
    nFields  = 0;
    fields   = nullptr;
}

Struct::Struct(int kind, Struct* elemType) {
    this->kind = kind;
    this->elemType = elemType;
    nFields = 0;
    fields  = nullptr;
}

// arrays and classes are reference types (null can be used for them)
bool Struct::isRefType() const {
    return kind == Arr || kind == Class;
}

// arrays: structural equivalence (compare the element types)
// all other types: name equivalence (must be the same node)
bool Struct::equals(const Struct* other) const {
    if (other == nullptr) return false;
    if (kind == Arr)
        return other->kind == Arr && elemType->equals(other->elemType);
    return this == other;
}

// used for the operands of == != < ...
// symmetric: null fits any reference type, from both sides
bool Struct::compatibleWith(const Struct* other) const {
    if (other == nullptr) return false;
    return equals(other)
        || (this == Tab::nullType && other->isRefType())
        || (other == Tab::nullType && isRefType());
}

// can a value of this type be stored in a variable of type dest?
// not symmetric: null -> class is ok, class -> null is not
bool Struct::assignableTo(const Struct* dest) const {
    if (dest == nullptr) return false;
    if (equals(dest)) return true;
    if (this == Tab::nullType && dest->isRefType()) return true;
    // len has a parameter of type "array of noType": any array fits
    if (kind == Arr && dest->kind == Arr && dest->elemType == Tab::noType) return true;
    return false;
}
