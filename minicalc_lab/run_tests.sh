#!/bin/sh
# Runs every test and compares with the expected output.
pass=0; fail=0
check() {   # $1 = name, $2 = flags
    ./calc $2 < tests/$1.mc > /tmp/calc_$$.out 2>&1
    exp=tests/$1.out; [ -n "$2" ] && exp=tests/$1_p.out
    if diff -u "$exp" /tmp/calc_$$.out > /tmp/calc_$$.diff; then
        echo "PASS  $1 $2"; pass=$((pass+1))
    else
        echo "FAIL  $1 $2"; cat /tmp/calc_$$.diff; fail=$((fail+1))
    fi
}
check t1_basic
check t2_errors
check t3_postfix -p
check t4_syntax
check t5_ext
check t5_ext -p
rm -f /tmp/calc_$$.out /tmp/calc_$$.diff
echo "$pass passed, $fail failed"
[ $fail -eq 0 ]
