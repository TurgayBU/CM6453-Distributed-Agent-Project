// t1: precedence, associativity, parentheses, integer division
begin
  x := 20 - 6 - 4;              // left associative: 10, not 18
  print x;
  print 100 / 10 / 5;           // 2, not 50
  y := x * (3 + 4) - 2;         // 68
  print y;
  print (0 - 7) / 2;            // -3: C division truncates toward zero
  print 2 + 3 * 4 - 8 / 2 / 2;  // 12
  x := x + 1;                   // re-assignment uses the old value
  print x;                      // 11
end
