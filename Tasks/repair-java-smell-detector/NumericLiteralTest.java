import Designite.smells.implementationSmells.JavaNumericLiteral;

public final class NumericLiteralTest {
    public static void main(String[] args) {
        String[] clean = {"0", "1", "0L", "1L", "0b0", "0B0001L", "00", "01",
                "0x0", "0X1L", "0.0", "1.0f", "1D", "1e0", "0x1.0p0", "0x0p0f"};
        String[] magic = {"2", "42L", "0b10000000", "0B1_010L", "077", "0xffffffff",
                "0xff51afd7ed558ccdL", "0xc4ceb9fe1a85ec53L", "0x87c37b91114253d5L",
                "9223372036854775808L", "3.14f", "2e3", "0x1.fp3", "0xfeed"};
        for (String token : clean) {
            if (!JavaNumericLiteral.isZeroOrOne(token)) throw new AssertionError(token);
        }
        for (String token : magic) {
            if (JavaNumericLiteral.isZeroOrOne(token)) throw new AssertionError(token);
        }
        try {
            JavaNumericLiteral.isZeroOrOne("0b102");
            throw new AssertionError("Invalid literal was accepted");
        } catch (NumberFormatException expected) {
            // Invalid input must not become a clean literal.
        }
        System.out.println("Numeric literal controls passed.");
    }
}
