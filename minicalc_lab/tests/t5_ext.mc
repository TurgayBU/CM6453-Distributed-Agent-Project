// t5: Task 3 (modulo) and Task 4 (unary minus)
begin
  print 17 % 5;            // 2
  print 20 % 7 * 2;        // 12: same precedence as *, left associative
  print 7 * 20 % 7;        // 0:  (7 * 20) % 7
  print 100 / 7 % 4;       // 2:  (100 / 7) % 4 = 14 % 4
  print 2 + 10 % 4;        // 4:  % binds tighter than +
  print 5 % 0;             // modulo by zero
  print 5 % zz;            // only "undefined zz", no modulo message
  print -(2 + 3) * 4;      // -20
  print 3 - -2;            // 5
  print -7 % 2;            // -1: C remainder has the sign of the left operand
  print -7;                // -7
  print --4;               // 4
  print -x;                // undefined x, reported once
  x := -3;
  print x * -x;            // -9
  print 1 - -(-1);         // 0
  print -(10 % 0);         // modulo by zero, reported once
end
