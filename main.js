document.addEventListener("DOMContentLoaded", () => {

  // ===== SLIDER =====
  const slides = document.querySelectorAll('.slide');
  let currentSlide = 0;

  if (slides.length > 0) {
    function showSlide(index) {
      slides.forEach(slide => slide.classList.remove('active'));
      slides[index].classList.add('active');
    }

    function nextSlide() {
      currentSlide = (currentSlide + 1) % slides.length;
      showSlide(currentSlide);
    }

    showSlide(currentSlide);
    setInterval(nextSlide, 4000);
  }

  // ===== HAMBURGER MENU =====
  const hamburger = document.getElementById("hamburger");
  const navLinks = document.getElementById("navLinks");

  if (hamburger && navLinks) {
    hamburger.addEventListener("click", () => {
      navLinks.classList.toggle("active");
      hamburger.classList.toggle("active");
    });
    
    // Close menu when clicking outside
    document.addEventListener("click", (e) => {
      if (!hamburger.contains(e.target) && !navLinks.contains(e.target)) {
        navLinks.classList.remove("active");
        hamburger.classList.remove("active");
      }
    });
  }

  // ===== CART COUNT INIT =====
  updateCartCount();
});


// ===== CART SYSTEM =====
function getCart() {
  return JSON.parse(localStorage.getItem('cart')) || [];
}

function saveCart(cart) {
  localStorage.setItem('cart', JSON.stringify(cart));
  updateCartCount();
}

function updateCartCount() {
  const cart = getCart();
  const countEl = document.querySelector('.cart-count');
  if (countEl) {
    const totalQty = cart.reduce((sum, item) => sum + item.qty, 0);
    countEl.textContent = totalQty;
  }
}

// ===== ADD SERVICE TO CART (with days calculation) =====
function addServiceToCart(name, pricePerDay) {
  // Get rental days from session if car is reserved
  const cartData = sessionStorage.getItem('rentalDays');
  const days = cartData ? parseInt(cartData) : 1;
  
  let cart = getCart();
  
  // Check if service already exists
  let existing = cart.find(item => item.name === name);
  
  if (existing) {
    existing.qty += 1;
    existing.days = days;
    existing.total = existing.qty * pricePerDay * days;
  } else {
    cart.push({
      name: name,
      pricePerDay: Number(pricePerDay),
      days: days,
      qty: 1,
      total: Number(pricePerDay) * days
    });
  }
  
  saveCart(cart);
  
  // Send to Flask session
  fetch("/save-services", {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      services: cart
    })
  });
  
  alert(name + " u shtua në shportë! (" + days + " ditë)");
}

// =======================
// RENDER CART PAGE
// =======================
function renderCart() {
  // Send services to Flask
  fetch("/save-services", {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      services: getCart()
    })
  });

  const itemsContainer = document.getElementById("cartItems");
  const emptyEl = document.getElementById("cartEmpty");
  const summaryEl = document.getElementById("cartSummary");
  const totalEl = document.getElementById("cartTotal");

  if (!itemsContainer) return;

  const cart = getCart();

  if (cart.length === 0) {
    if (emptyEl) emptyEl.style.display = "block";
    if (summaryEl) summaryEl.style.display = "none";
    itemsContainer.innerHTML = "";
    return;
  }

  if (emptyEl) emptyEl.style.display = "none";
  if (summaryEl) summaryEl.style.display = "block";

  let total = 0;
  itemsContainer.innerHTML = "";

  cart.forEach((item, index) => {
    const itemTotal = item.total || (Number(item.pricePerDay || item.price) * Number(item.days || 1) * Number(item.qty));
    total += itemTotal;

    itemsContainer.innerHTML += `
      <div class="cart-item">
        <div class="cart-item-name">${item.name}</div>
        <div class="cart-item-qty">Sasia: ${item.qty} | Ditë: ${item.days || 1}</div>
        <div class="cart-item-price">€${itemTotal.toFixed(2)}</div>
        <button class="cart-remove" onclick="removeFromCart(${index})">Hiq</button>
      </div>
    `;
  });

  if (totalEl) {
    totalEl.textContent = total.toFixed(2) + " €";
  }
}

// REMOVE ITEM
function removeFromCart(index) {
  const cart = getCart();
  cart.splice(index, 1);
  saveCart(cart);
  renderCart();
}

// AUTO LOAD CART PAGE
document.addEventListener("DOMContentLoaded", renderCart);

// Legacy function for backward compatibility
function addToCart(name, price) {
  addServiceToCart(name, price);
}

document.addEventListener("DOMContentLoaded", updateCartCount);
